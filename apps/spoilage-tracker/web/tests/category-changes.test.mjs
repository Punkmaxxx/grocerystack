import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { permissionsFor } from "../src/util.js";
import { handleCategoryChanges } from "../src/category_changes.js";
function makeD1(){const db=new DatabaseSync(":memory:");function wrap(sql){const stmt=db.prepare(sql);const api={_p:[],bind(...a){api._p=a;return api;},async first(){const r=stmt.get(...api._p);return r?{...r}:null;},async all(){return{results:(stmt.all(...api._p)||[]).map(r=>({...r}))};},async run(){const r=stmt.run(...api._p);return{success:true,meta:{changes:Number(r.changes||0),last_row_id:Number(r.lastInsertRowid||0)}};}};return api;}return{prepare:wrap,exec(s){db.exec(s);},_db:db};}
function schema(d1){d1.exec(`
 CREATE TABLE inventory_databases(slug TEXT PRIMARY KEY,label TEXT,sort_order INTEGER DEFAULT 0,deleted INTEGER DEFAULT 0);
 CREATE TABLE inventory_categories(name TEXT PRIMARY KEY,created_at TEXT,rev INTEGER DEFAULT 0,deleted INTEGER DEFAULT 0);
 CREATE TABLE inventory_products(db_slug TEXT,upc TEXT,title TEXT,category TEXT,deleted INTEGER DEFAULT 0,updated_at TEXT DEFAULT '',updated_by TEXT DEFAULT '',rev INTEGER DEFAULT 0,PRIMARY KEY(db_slug,upc));
 CREATE TABLE activity_log(id INTEGER PRIMARY KEY AUTOINCREMENT,at TEXT,actor TEXT,actor_role TEXT,device TEXT DEFAULT '',action TEXT,db_slug TEXT DEFAULT '',target TEXT DEFAULT '',detail TEXT DEFAULT '');
 CREATE TABLE category_change_requests(id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT DEFAULT 'merge',old_name TEXT,new_name TEXT,note TEXT DEFAULT '',status TEXT DEFAULT 'pending',requested_by_id INTEGER DEFAULT 0,requested_by_username TEXT DEFAULT '',requested_by_name TEXT DEFAULT '',approved_by TEXT DEFAULT '',rejected_by TEXT DEFAULT '',applied_at TEXT DEFAULT '',created_at TEXT DEFAULT '',updated_at TEXT DEFAULT '',preview_json TEXT DEFAULT '{}',result_json TEXT DEFAULT '{}',rev INTEGER DEFAULT 1);
 INSERT INTO inventory_databases VALUES('baking','Baking',0,0),('bread','Bread',1,0),('frozen','Frozen',2,0);
 INSERT INTO inventory_categories VALUES('Bakery & Bread','2026-01-01',1,0),('Bread','2026-01-01',1,0),('Deserts','2026-01-01',1,0),('Unused','2026-01-01',1,0);
 INSERT INTO inventory_products(db_slug,upc,title,category,rev) VALUES('baking','111','Cake','Bakery & Bread',1),('bread','222','Loaf','Bakery & Bread',1),('bread','333','Roll','Bread',1),('frozen','444','Pie','Deserts',1),('frozen','555','Odd','Orphan Cat',1);
`);}
const A={id:1,username:'admin1',display_name:'Admin One',role:'admin',via:'session',permissions:permissionsFor('admin')};
const M={id:2,username:'mgr1',display_name:'Manager One',role:'manager',via:'session',permissions:permissionsFor('manager')};
const S={id:3,username:'staff1',display_name:'Staff One',role:'staff',via:'session',permissions:permissionsFor('staff')};
const req=(m,p,b)=>new Request(`https://x.test${p}`,{method:m,headers:{'content-type':'application/json'},body:b===undefined?undefined:JSON.stringify(b)});
const call=async(m,p,b,env,auth)=>{const r=await handleCategoryChanges(req(m,p,b),env,auth,new URL(`https://x.test${p}`));return{status:r.status,data:await r.json()};};
test('category audit detects registry gaps/unused and manager/admin gate',async()=>{
 const d1=makeD1();schema(d1);const env={DB:d1};
 let o=await call('GET','/api/category-changes/audit',undefined,env,S);assert.equal(o.status,403);
 o=await call('GET','/api/category-changes/audit',undefined,env,M);assert.equal(o.status,200);
 assert.deepEqual(o.data.missing_registry,['Orphan Cat']);assert.deepEqual(o.data.unused_registry,['Unused']);
 assert.equal(o.data.categories.find(c=>c.name==='Bakery & Bread').count,2);
});
test('category change request preview + admin approval merges products and repairs registry',async()=>{
 const d1=makeD1();schema(d1);const env={DB:d1};
 let o=await call('POST','/api/category-changes/preview',{old_name:'Bakery & Bread',new_name:'Bread'},env,M);assert.equal(o.status,200);
 assert.equal(o.data.preview.product_count,2);assert.equal(o.data.preview.new_registry_exists,true);
 o=await call('POST','/api/category-changes',{old_name:'Bakery & Bread',new_name:'Bread',note:'Align desktop rename'},env,M);assert.equal(o.status,201);
 const id=o.data.request.id;assert.equal(o.data.request.status,'pending');
 o=await call('POST','/api/category-changes',{old_name:'Bakery & Bread',new_name:'Bread'},env,M);assert.equal(o.status,409);
 o=await call('POST',`/api/category-changes/${id}/approve`,undefined,env,M);assert.equal(o.status,403);
 o=await call('POST',`/api/category-changes/${id}/approve`,undefined,env,A);assert.equal(o.status,200);
 assert.equal(o.data.request.status,'applied');assert.equal(o.data.result.updated,2);
 const rows=d1._db.prepare("SELECT db_slug,upc,category FROM inventory_products ORDER BY db_slug,upc").all();
 assert.equal(rows.find(r=>r.upc==='111').category,'Bread');assert.equal(rows.find(r=>r.upc==='222').category,'Bread');
 assert.equal(rows.find(r=>r.upc==='333').category,'Bread');assert.equal(rows.find(r=>r.upc==='444').category,'Deserts');
 const regs=d1._db.prepare("SELECT name,deleted FROM inventory_categories WHERE name IN ('Bakery & Bread','Bread') ORDER BY name").all();
 assert.equal(regs.find(r=>r.name==='Bakery & Bread').deleted,1);assert.equal(regs.find(r=>r.name==='Bread').deleted,0);
 o=await call('POST',`/api/category-changes/${id}/reject`,undefined,env,A);assert.equal(o.status,400);
});
test('category change reject keeps products and informs audit; orphan category can be merged into new target',async()=>{
 const d1=makeD1();schema(d1);const env={DB:d1};
 let o=await call('POST','/api/category-changes',{old_name:'Orphan Cat',new_name:'Deserts'},env,M);assert.equal(o.status,201);const id=o.data.request.id;
 assert.equal(o.data.request.preview.product_count,1);
 o=await call('POST',`/api/category-changes/${id}/reject`,undefined,env,A);assert.equal(o.status,200);assert.equal(o.data.request.status,'rejected');
 assert.equal(d1._db.prepare("SELECT category FROM inventory_products WHERE upc='555'").get().category,'Orphan Cat');
 o=await call('POST','/api/category-changes',{old_name:'Orphan Cat',new_name:'Deserts'},env,M);assert.equal(o.status,201);
 o=await call('POST',`/api/category-changes/${o.data.request.id}/approve`,undefined,env,A);assert.equal(o.status,200);
 assert.equal(d1._db.prepare("SELECT category FROM inventory_products WHERE upc='555'").get().category,'Deserts');
});
