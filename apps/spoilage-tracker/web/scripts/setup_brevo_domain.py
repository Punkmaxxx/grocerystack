#!/usr/bin/env python3
"""Authenticate store.example.invalid in Brevo and publish the DNS records.

Reads credentials without printing them, in this order:

  * Brevo API v3 key:       BREVO_API_KEY env, then .brevo-api-key (repo root)
  * Cloudflare DNS API token: CLOUDFLARE_DNS_TOKEN env, then
    .cloudflare-dns-token (repo root). Needs Zone:Read + DNS:Edit on the
    store.example.invalid zone.

Both files are git-ignored; keep them chmod 600. The script:
  1. gets (or creates) the domain configuration in Brevo,
  2. upserts the Brevo DKIM, Brevo verification code, DMARC and SPF TXT
     records in Cloudflare DNS,
  3. verifies the records through DNS-over-HTTPS,
  4. calls Brevo's authenticate endpoint and reports verified/authenticated.

Nothing secret is printed. Run from anywhere:
  python3 web/scripts/setup_brevo_domain.py
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DOMAIN = "store.example.invalid"
ROOT = Path(__file__).resolve().parents[2]
BREVO_BASE = "https://api.brevo.com/v3"
CF_BASE = "https://api.cloudflare.com/client/v4"
DOH = "https://cloudflare-dns.com/dns-query"


def read_secret(env_name: str, filename: str) -> str:
    val = str(os.environ.get(env_name) or "").strip()
    if val:
        return val
    p = ROOT / filename
    if p.is_file():
        try:
            return p.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return ""


def api(url: str, method: str = "GET", headers: dict | None = None,
        body: dict | None = None, timeout: int = 30):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            txt = resp.read().decode()
            return resp.status, (json.loads(txt) if txt else {})
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            parsed = json.loads(txt) if txt else {}
        except ValueError:
            parsed = {"raw": txt[:500]}
        return e.code, parsed


def clean_host(host: str, domain: str) -> str:
    h = str(host or "").strip().strip(".").lower()
    if not h or h == "@" or h in (domain, f"{domain}."):
        return domain
    if h.endswith("." + domain):
        return h
    return f"{h}.{domain}"


def brevo_records(config: dict, domain: str) -> list[dict]:
    """Turn a Brevo domain config into DNS records for Cloudflare.

    Handles both the classic TXT DKIM setup (``dkim_record``) and Brevo's
    newer dual CNAME DKIM setup (``dkim1Record`` / ``dkim2Record``).  Brevo
    records include ``host_name``, ``type`` (TXT or CNAME) and ``value``.
    """
    dns_records = config.get("dns_records") or {}
    out: list[dict] = []

    for key, rec in dns_records.items():
        if not isinstance(rec, dict) or not rec:
            continue
        value = str(rec.get("value") or "").strip()
        if not value:
            continue
        low = str(key).lower()
        if low == "brevo_code":
            match = "brevo-code"
        elif low == "dmarc_record":
            match = "_dmarc"
        elif low == "spf_record":
            match = "spf"
        else:
            match = str(key)
        rtype = str(rec.get("type") or "TXT").strip().upper() or "TXT"
        out.append({
            "key": str(key),
            "name": clean_host(rec.get("host_name") or "", domain),
            "type": rtype,
            "content": value,
            "match": match,
        })

    # Standard Brevo SPF (present at the root) if the API did not return one.
    if not any(r["key"].lower() == "spf_record" for r in out):
        out.append({
            "key": "spf_record",
            "name": domain,
            "type": "TXT",
            "content": "v=spf1 include:spf.brevo.com ~all",
            "match": "spf",
        })
    return out


def normalize_txt(value: str) -> str:
    s = str(value or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    return s.replace('\\"', '"').strip()


def cf_request(token: str, path: str, method: str = "GET", body: dict | None = None):
    return api(CF_BASE + path, method,
               headers={"Authorization": f"Bearer {token}"},
               body=body)


def upsert_cloudflare_record(token: str, zone_id: str, desired: dict,
                             existing: list[dict]) -> str:
    name = desired["name"].lower()
    content = desired["content"]
    rtype = str(desired.get("type") or "TXT").upper()
    is_txt = rtype == "TXT"
    want = normalize_txt(content) if is_txt else content.strip().rstrip(".").lower()
    matches = [r for r in existing if str(r.get("type") or "").upper() == rtype
               and str(r.get("name") or "").strip(".").lower() == name]
    match_key = desired["match"]
    chosen = None
    if not is_txt:
        chosen = matches[0] if matches else None
    elif match_key == "spf":
        chosen = next((r for r in matches
                       if normalize_txt(r.get("content", "")).lower().startswith("v=spf1")), None)
        if chosen is not None:
            cur = normalize_txt(chosen.get("content", ""))
            if "include:spf.brevo.com" not in cur:
                # Merge Brevo into an existing SPF mechanism list.
                low = cur.lower()
                if "~all" in low:
                    idx = low.index("~all")
                    new_val = (cur[:idx].rstrip() + " include:spf.brevo.com ~all").strip()
                elif "-all" in low:
                    idx = low.index("-all")
                    new_val = (cur[:idx].rstrip() + " include:spf.brevo.com -all").strip()
                else:
                    new_val = cur.rstrip() + " include:spf.brevo.com"
                content = new_val
                want = normalize_txt(content)
    elif match_key == "brevo-code":
        chosen = next((r for r in matches
                       if normalize_txt(r.get("content", "")).lower().startswith("brevo-code")), None)
    elif match_key == "_dmarc":
        chosen = next((r for r in matches
                       if normalize_txt(r.get("content", "")).lower().startswith("v=dmarc1")), None)
    else:
        chosen = matches[0] if matches else None

    cur_val = ""
    if chosen is not None:
        cur_raw = str(chosen.get("content", ""))
        cur_val = normalize_txt(cur_raw) if is_txt else cur_raw.strip().rstrip(".").lower()
    if chosen is not None and cur_val == want:
        return "already present"
    payload = {"type": rtype, "name": desired["name"], "content": content, "ttl": 1}
    if rtype == "CNAME":
        payload["proxied"] = False
    if chosen is not None:
        rid = chosen["id"]
        status, data = cf_request(token, f"/zones/{zone_id}/dns_records/{rid}",
                                  method="PUT", body=payload)
        action = "updated"
    else:
        status, data = cf_request(token, f"/zones/{zone_id}/dns_records",
                                  method="POST", body=payload)
        action = "created"
    if status not in (200, 201) or not (isinstance(data, dict) and data.get("success")):
        errs = data.get("errors") if isinstance(data, dict) else data
        raise RuntimeError(f"Cloudflare {action} failed for {desired['key']} "
                           f"({desired['name']}): HTTP {status} {errs}")
    return action


def doh_records(name: str, rtype: str = "TXT") -> list[str]:
    url = DOH + "?" + urllib.parse.urlencode({"name": name, "type": rtype})
    req = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            d = json.loads(resp.read().decode())
        if rtype == "TXT":
            return [normalize_txt(a.get("data", ""))
                    for a in (d.get("Answer") or [])]
        return [str(a.get("data", "")).strip().rstrip(".").lower()
                for a in (d.get("Answer") or [])]
    except Exception:
        return []


def compact_txt(value: str) -> str:
    return "".join(str(value or "").replace('"', "").split())


def wait_for_dns(records: list[dict], timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while True:
        missing = []
        for rec in records:
            rtype = str(rec.get("type") or "TXT").upper()
            vals = doh_records(rec["name"], rtype)
            if rtype == "TXT":
                expected = compact_txt(rec["content"])
                ok = any(compact_txt(v) == expected for v in vals)
            else:
                expected = str(rec["content"]).strip().rstrip(".").lower()
                ok = any(v == expected for v in vals)
            if not ok:
                missing.append(rec)
        if not missing:
            return True
        if time.time() >= deadline:
            for rec in missing:
                print(f"  DNS not yet visible: {rec['key']} ({rec['type']}) at {rec['name']}")
            return False
        time.sleep(5)


def main() -> int:
    brevo_key = read_secret("BREVO_API_KEY", ".brevo-api-key")
    cf_token = read_secret("CLOUDFLARE_DNS_TOKEN", ".cloudflare-dns-token")
    if not brevo_key:
        print("Missing Brevo API v3 key: set BREVO_API_KEY or save it in "
              f"{ROOT / '.brevo-api-key'} (chmod 600, git-ignored).")
        return 2
    if not cf_token:
        print("Missing Cloudflare DNS API token: set CLOUDFLARE_DNS_TOKEN or save it in "
              f"{ROOT / '.cloudflare-dns-token'} (Zone:Read + DNS:Edit, chmod 600, git-ignored).")
        return 2
    bh = {"api-key": brevo_key}

    # 1. Brevo domain configuration (create if absent)
    status, config = api(f"{BREVO_BASE}/senders/domains/{DOMAIN}", headers=bh)
    if status == 404:
        print("Adding domain to Brevo ...")
        # Brevo's v3 create-domain endpoint takes {"name": ...} (a "domain"
        # field is ignored and rejected as EMPTY_DOMAIN).
        status, config = api(f"{BREVO_BASE}/senders/domains", method="POST",
                             headers=bh, body={"name": DOMAIN})
        if status not in (200, 201):
            print("Brevo add-domain failed:", status,
                  config.get("message") or config.get("error") or sorted(config.keys()))
            return 1
    elif status != 200:
        print("Brevo get-domain failed:", status,
              config.get("message") or config.get("error") or sorted(config.keys()))
        return 1
    print("Brevo domain status:", {k: config.get(k) for k in ("domain", "domain_name", "verified", "authenticated")})
    records = brevo_records(config, DOMAIN)
    if not any("dkim" in str(r["key"]).lower() for r in records):
        print("Brevo response did not include a DKIM record; keys:",
              sorted(((config.get("dns_records") or {}).keys())))
        return 1

    # 2. Cloudflare zone + DNS upserts
    status, zdata = cf_request(cf_token, f"/zones?name={DOMAIN}")
    if status != 200 or not (zdata.get("success") and zdata.get("result")):
        print("Cloudflare zone lookup failed:", status,
              zdata.get("errors") if isinstance(zdata, dict) else zdata)
        return 1
    zone_id = zdata["result"][0]["id"]
    status, rdata = cf_request(cf_token, f"/zones/{zone_id}/dns_records?per_page=100")
    if status != 200 or not rdata.get("success"):
        print("Cloudflare DNS list failed:", status,
              rdata.get("errors") if isinstance(rdata, dict) else rdata)
        return 1
    existing = rdata.get("result") or []
    for rec in records:
        action = upsert_cloudflare_record(cf_token, zone_id, rec, existing)
        print(f"Cloudflare {rec['type']} {rec['key']} @ {rec['name']}: {action}")
        # Refresh list after create/update
        if action in ("created", "updated"):
            status, rdata = cf_request(cf_token, f"/zones/{zone_id}/dns_records?per_page=100")
            existing = rdata.get("result") or []

    # 3. Wait for DNS visibility
    visible = wait_for_dns(records)
    print("DNS records visible via Cloudflare DoH:", visible)

    # 4. Brevo authentication check
    status, auth = api(f"{BREVO_BASE}/senders/domains/{DOMAIN}/authenticate",
                       method="PUT", headers=bh)
    print("Brevo authenticate:", status,
          auth.get("message") or auth.get("error") or auth)
    for attempt in range(6):
        status, cfg = api(f"{BREVO_BASE}/senders/domains/{DOMAIN}", headers=bh)
        if status == 200:
            recs = cfg.get("dns_records") or {}
            states = {k: bool(v.get("status")) for k, v in recs.items() if isinstance(v, dict)}
            print("Brevo verify:", {"verified": cfg.get("verified"),
                                    "authenticated": cfg.get("authenticated"),
                                    "dns_status": states})
            if cfg.get("authenticated"):
                print("BREVO_DOMAIN_AUTHENTICATED")
                return 0
        if attempt < 5:
            time.sleep(5)
    print("Brevo has not reported authenticated yet; check any DNS records shown as pending "
          "in the Brevo dashboard (SPF may need extra propagation).")
    return 3


if __name__ == "__main__":
    sys.exit(main())
