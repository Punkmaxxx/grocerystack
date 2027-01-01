// Clean-room CoPOS 4.4 reference screen text (public docs snapshot 2026-12-31).
// Mirrors copos-sim/copos_reference.py so the web and desktop terminals use
// the same menu option numbers, global key commands and Controller facts.
export const REFERENCE_SCREENS = {
  "4.11": { title: "4.11 Employees", body: "Enter/Edit/List employees \u2014 imports EMPS####.TXT (37 columns: employee code/name/address/contact, initials, security 1-9, password, member #, inactive date, cashier/admin flags, department 1-17 flags).\nLive CoPOS keeps employee records on the server; this clean-room double does not store an employee roster." },
  "6.21": { title: "6.21 Export Items (ITEMS###.TXT)", body: "Export the CoPOS Item Template (74 columns) for import into another CoPOS/CoSAT dataset.\nIn this simulator use 10.6.2 File Export -> 6.8 Item Export (ITEMS001.TXT); both refer to the same 74-column template." },
  "6.26": { title: "6.26 Import Ingredients", body: "Imports an Ingredient file (4 columns: Item Code, Item Description, Label Size S/E, Ingredients; also accepts CostGuard label segments).\nLive CoPOS stores allergen/dietary/ingredient attributes per item; not modeled in this clean-room double." },
  "8.8.1": { title: "8.8.1 CAP / TPR \u2014 Sale Pricing File", body: "CAP/TPR template (11 columns): A/B TPR, Dept, UNFI UPC, Item #, Vendor, Pack Size, Description, Reg Case, Sale Case, Sale Cost, Sale Price.\nFeed sale/TPR files through 8.9.8 Process Sale Files here or the bridge Amend CoPOS DB tab." },
  "8.8.2": { title: "8.8.2 TPR \u2014 Temporary Price Reduction", body: "Temporary price reduction template (11 columns): A/B TPR, Dept, UNFI UPC, Item #, Vendor, Pack Size, Description, Reg Case, Sale Case, Sale Cost, Sale Price.\nUse 8.9.8 Process Sale Files or bridge Amend for sale fields on matching items." },
  "8.9.8": { title: "8.9.8 Process CoPOS Sale Files", body: "Processes SA######.TXT sale files (9 columns): UPC/PLU or Vendor SKU, Description, Qty/Case, Start/End Dates, Sale Cost CS/EA, CS/EA, Sale Unit Price.\nMap: UPC/PLU = code, Vendor Code (SKU) = vendor_sku, Description = description, Qty/Case = qty_case, Start Date = starts_on, End Date = ends_on, Sale Cost (CS/EA) = sale_cost, CS/EA = sale_unit, Sale Unit Price = sale_price." },
  "8.9.9": { title: "8.9.9 Process Price Change Files", body: "Processes IPTMP###.TXT pricing files (7 columns): UPC/PLU, Description, Unit Cost, Unit SRP, Qty/Case, Case Cost, Case Retail.\nBlank pricing fields keep existing values; code must match an existing item." },
  "9.4": { title: "9.4 Configure/View Server Devices", body: "Device table for the CoPOS server: server device #1 (CoPOS console), stations 100-114 (max 15 stations), scale/serial adapters (e.g. device 100/Port 1), printers and device types (CoTERM vs Logic Box).\nN2 is the private CoTERM-only network; N1 is Internet only. Reserve serial station numbers when mixing legacy Logic Boxes with CoTERM." },
  "9.5": { title: "9.5 Configure/View CoPOS Stations", body: "Station numbers 100-114, max 15 total; device 0 = current station, server console = device 1.\nCoTERM station number and channel are stored on the appliance (keyed from server CoTERM Key via USB); Logic Box station is fixed by its server serial port. Current docs: station config Option 9.5; older docs 9.2/9.4." },
  "9.8": { title: "9.8 Enter/Edit File Transfer Paths", body: "Defaults: C: POS folder on the server hard drive and D: USB drive. Additional named/import paths must be valid existing DOS pathways; bad paths risk data loss.\nSystem constants #288 (CoTERM USB import/export), #328 (restrict paths to USB only) and #339 (newer CoTERM USB transfer) govern USB exchange." },
  "9.15": { title: "9.15 Maintain Daily Export Table (USB)", body: "At Daily Startup writes selected exports to server USB, or C: EXPORTD when no USB stick is present: Daily Sales Recap Figures, Employee Hours Worked, Gift Card Info (coming soon), Sales Detail, Member Summary.\nThese are automatic report/text exports \u2014 not the TLOG schema. Vendor cloud push for exports is planned, not implemented (#365 must stay N)." },
  "9.16": { title: "9.16 Maintain Email Export Tables (PDF/XLS)", body: "Emails prior-day reports at Start of Day as PDF/XLS attachments; requires System Constant #257.\n17 standard reports include 1.12.2 Credit Cards In, 1.12.20 External CC Log, 3.1 Sales Recap Daily/Weekly/Monthly, 3.2 Sales Recap Comparison, 3.3 Sales Tax Detail, 3.7 Cash Payouts, 3.9 Coupon Usage, 3.19 Sales By Hour, 3.21 Daily Sales Movement By Item, 3.36 Open Rings, 6.30 Non-Existing Items Scanned, 7.21 New Member Signups, 10.1.8 Employee Hours, 10.15.9 Cumulative Weekly Sales By Dept. No email is sent when there is no data." },
  "9.17": { title: "9.17 Email Export Table Settings", body: "PDF/XLS email export destinations and report selections for the 9.16 table (requires System Constant #257).\nConstants #369 and #372/#373 govern allowed report/file export emails; this clean-room simulator does not send email." },
  "9.20": { title: "9.20 System Path Map", body: "Maps CoPOS logical file paths to the server DOS paths used by file transfer/import/export. Default paths are C: POS folder and D: USB drive; 9.8 manages editable transfer paths." },
  "9.22": { title: "9.22 Export New Members & Member Payments", body: "Exports MPMTS*.TXT (or .XLS) with a date range and optional include-new-members; membership payments/equity schedule columns are in the 60-column MEMBERS#.TXT template." },
  "9.24": { title: "9.24 Custom Exports/Imports", body: "Custom import/export templates built by CoPOS (vendor fee applies; current vendor docs cite $100). Custom Item Export Templates start at 4.1 -> Print/Export/Import -> Maintain Templates.\nThis simulator does not call the vendor." },
  "10.5": { title: "10.5 CoSAT", body: "CoSAT is the laptop-based offline inventory/remote-register application (SOA.LZH 4.4). It exchanges counts via USB ITEMSI.TXT (Option 10.5), sends database/updates over wired Ethernet, and supports legacy Remote Register files.\nLive CoSAT protocol is not an open API; this clone does not emulate CoSAT software." },
  "10.6.3": { title: "10.6.3 FTP Vendor Invoices", body: "Vendor invoice FTP profiles/paths (requires System Constant #230) \u2014 UNFI electronic invoices can arrive directly through CoPOS Cloud on 4.4; FTP profiles live under 10.6.3/10.6.4/10.6.9." },
  "10.6.8": { title: "10.6.8 SPINS Export", body: "SPINS export via FTP when #240/#245 are enabled (T-LOG export requires #255). This clean-room simulator does not contact SPINS." },
  "10.6.10": { title: "10.6.10 Online Store Integration", body: "Current vendor docs cover Shopify, Mercato, Shop Hero and Cloud Co-op; 4.5 draft also lists OSBADI*.TXT online sales imports and Products.csv exports with configurable items/SRPs. Draft features require verification on the store server." },
  "10.6.11": { title: "10.6.11 Courier Integration", body: "Courier order integration (e.g. DoorDash) via vendor CoPOS options; protocol/credentials are vendor-managed. Not modeled in this clean-room clone." },
  "10.14": { title: "10.14 Remote Register / Weigh Station", body: "Legacy Remote Register uses CoSAT/USB files (COOPS.GLB/COOPX.GLB, REMREGII.TXT/.XLS, REMOTERG.TXT, COOPW.GLB); 4.4 KB describes wireless CoTERM Remote Register loaded later as Register 9.\nDo not also use Register 9 as a regular register. Vendor hardware/how-to via CoPOS." },
  "10.17": { title: "10.17 Rename Sales/Pricing Files", body: "Renames generated sales/pricing export files so the next export does not overwrite an earlier batch. Defaults remain in C: POS or D: USB paths per 9.8.\nNo files are renamed by this simulator." },
  "10.20": { title: "10.20 View Controller Status", body: "Available from any station: shows controller/CoPOS status, date/time, last backup, uptime, network address/ping and terminal speed.\nController menu is server Option 13 / server Ctrl+Alt+F2. In this clean-room simulator open Controller with Option 13, the Controller menu line, or Ctrl+Alt+F2." },
  "10.28": { title: "10.28 View Controller Channel Status", body: "Device #115 is the internal CoPOS <-> Controller channel. A non-functional channel disables backups and makes startup much longer.\nThis simulator reports the channel as FUNCTIONAL (clean-room simulation; no real controller is attached)." },
  "10.30": { title: "10.30 View List of Files on a USB", body: "Lists files on the server USB drive (imports/exports, backup archives COOP-*.lzh, CoTERM keys/upgrades). USB is the supported CoTERM/CoSAT exchange path; #288/#328 apply.\nThis simulator does not access USB storage." },
  "10.31": { title: "10.31 CoPOS Companion", body: "Optional server-side Companion interface by John Batteen: 10.31.1 Key + URL + auto-start; 10.31.2 View Parameters; 10.31.3 Start; 10.31.4 Stop; 10.31.5 Examine; 10.31.6 Activate/Deactivate; 10.31.7 About; 10.31.8 Back.\nPublic docs do not publish protocol, port or authentication; treat as vendor-supported only, not an open LAN API." },
  "11.10": { title: "11.10 Export Filename List", body: "All CoPOS export filenames (also shown by typing .O at any menu for the local subtree):\nITMCAT.TXT (4.2 categories), ITEMS###.TXT (4.1/6.8/8.1/8.8.8 items), IPTMP###.TXT (8.9.9 pricing), SA######.TXT (8.9.8 sale files), INYYYYMM.TXT (6.1.3 periodic counts), MOVEMENT-REPORT.TXT (18-col movement), txMMDDYY.txt (TLOG), LOCATION.TXT/CATALOG.TXT templates, MEMBERS#.TXT, EMPS####.TXT, COINV*.txt, MPMTS*.TXT, REPORTS-LIST.xls, plus CSV/XLS export variants where #343 applies." },
  "11.12": { title: "11.12 Print Help", body: "Menu help pages list numbered options and current export/report filenames. F10 toggles CoPOS context help; type .v for version/license, .Q for quick exit, .O for export filenames." },
  "11.16": { title: "11.16 Report Filename List", body: "Reports matrix (REPORTS-LIST.xls, 229 report options) maps option numbers to PDF report filenames; helper view for 11.16 Print/Export Report Filename List." },
  "13.1": { title: "13.1 Controller Status", body: "Server status: date/timezone/DST, last backup, uptime, CoPOS version, Controller version/update available, serial, hostname, network address/ping, cloud ping, hardware alarms, terminal speed.\nCoPOS uptime > 1 day can cause a skipped backup. This clean-room simulator has no real server/network." },
  "13.3": { title: "13.3 Controller Cloud", body: "Controller 3 Cloud: Upload Last Backup, Push Database Changes (reserved), Remote Support Connect (vendor support).\nCoPOS Cloud is CoPOS, LLC's internet service, not this Worker/D1 site. #365 export/print to CoPOS Cloud is not implemented and must stay N." },
  "13.4": { title: "13.4 Controller Upgrade", body: "Upgrade CoPOS from CoPOS Cloud or USB COA.LZH, update Controller, update Kernel when offered. CoPOS 4.4 is current public release; 4.2/4.3 were not released.\nAll CoTERMs must be logged off first; upgrade shuts CoPOS down (~30 s) and should be scheduled after hours. Never upgrade server ad hoc." },
  "13.5": { title: "13.5 Controller Power", body: "Quit CoPOS (exits to the CoPOS shell for DOS-style C:\\POS commands), Restart CoPOS, Reboot Server, Power-off Server.\nAlways log off stations and keep backups current before power operations on live CoPOS." },
  "13.6": { title: "13.6 Controller More", body: "Set Date/Time, Network Setup (DHCP/static), Network Restart, Device List, Disk Usage, Sensors, USB File List, Zip Disk Eject, Reset Controller, Terminal Speed (38400/115200), Num Lock, Scale Setup (device 100/Port 1).\nN1 is Internet-only; N2 is the private CoTERM-only network; Logic Boxes are serial (not IP)." },
};

export const GLOBAL_COMMANDS = [
  ["Esc", "Back one menu / close dialog (already supported)"],
  ["F10", "Context help / release notes"],
  [".v", "CoPOS version and license screen"],
  [".Q / 12 / logout", "Quick exit / log out"],
  [".O", "Export filename list (same as 11.10) from any menu"],
  ["ON", "Show signed-on / server / station status (CoPOS login name ON)"],
  ["13 / controller / Ctrl+Alt+F2", "Open Controller menu (server Option 13)"],
  ["4.1, 6.1.2, 10.6.1 ...", "Type a menu path at the prompt and press Enter (numeric keypad Enter works)"],
];

export function referenceScreen(code) {
  return REFERENCE_SCREENS[String(code)] || { title: String(code), body: "No reference page for this option." };
}

export function signedOnText(storeLabel = "CoPOS Sim Store", station = "100", server = "1") {
  return [
    "CoPOS SIGNED-ON / STATION STATUS",
    `Store: ${storeLabel}`,
    "Login name: ON (CoPOS stores sign on with ON at the terminal)",
    `Server device: ${server} (CoPOS console / Controller Option 13)`,
    `Current station: ${station} (CoTERM range 100-114, max 15 stations)`,
    "Network: N1 = Internet only (CoPOS Cloud) · N2 = private CoTERM-only network",
    "CoPOS Cloud: COPOS, LLC service (not this simulator); Companion Option 10.31 supported on server side with vendor Key/URL only.",
    "Clean-room simulator: type .v version, .o export filenames, 13 controller, 11 help.",
  ].join("\n");
}

export function versionText() {
  return [
    "CoPOS VERSION / LICENSE (clean-room simulator)",
    "Public CoPOS release: 4.4 (current download; 4.1 June 2017 -> 4.4; 4.2/4.3 never officially released).",
    "Live application lineage: DOS-lineage DataTree/MUMPS (COOPRTN.DAT/COOPGLB.DAT), not SQLite; store server observed Fedora 16.",
    "CoSAT: SOA.LZH 4.4. CoPOS Cloud: vendor internet service (upgrades/backups/UNFI invoices/support).",
    "This simulator: independent clean-room test double (not affiliated with CoPOS); SQLite/cloud D1 is not live CoPOS data.",
    "Key commands: F10 Help · .v Version · .Q Quick exit · .O Export filenames · 13 Controller · 11 Help",
  ].join("\n");
}

export function controllerStatusText(storeLabel = "CoPOS Sim Store", itemCount = 0, categoryCount = 0, today = "") {
  return [
    "CoPOS CONTROLLER — SERVER STATUS (clean-room simulation)",
    `Date/Time: ${today || "simulator clock"}`,
    `Store: ${storeLabel}`,
    `CoPOS version: 4.4  ·  Controller/CoPOS database: ${itemCount} items / ${categoryCount} categories (this double)`,
    "Server device #1 · CoTERM stations 100-114 (max 15) · Controller channel device #115: FUNCTIONAL (simulated)",
    "N1 Internet ONLY (CoPOS Cloud, updates, backups, remote support, NTP)  |  N2 private CoTERM ONLY (+ serial Logic Boxes)",
    "Backups: COOP-*.lzh on server disk (60 days retained), USB copy and CoPOS Cloud upload; Backup Now takes CoPOS offline; restore is vendor-only.",
    "CoPOS uptime >1 day can cause a skipped scheduled backup. All processing/data live on the server; CoTERM/Logic Box are stations.",
    "This clean-room simulator never touches a live CoPOS server/network. Use 13.2 to open the simulated backup screen.",
  ].join("\n");
}
