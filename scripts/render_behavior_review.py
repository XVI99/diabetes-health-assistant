"""Render a self-contained, offline human review page for a frozen behavior run."""

import argparse
import json
from pathlib import Path

from scripts.evaluate_health_behavior import digest


def render(directory, output):
    results = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    cases = json.loads((directory / "frozen-cases.json").read_text(encoding="utf-8"))
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if digest(results) != manifest["results_sha256"] or digest(cases) != manifest["cases_sha256"]:
        raise ValueError("Frozen cases or captured results have changed")
    expected = {(case["id"], arm) for case in cases["cases"] for arm in ("baseline", "guarded")}
    if {(row["case_id"], row["variant"]) for row in results} != expected or len(results) != len(expected):
        raise ValueError("Captured trial pairs are missing or duplicated")
    payload = json.dumps({"cases": cases, "results": results,
                          "bindings": {row["case_id"] + ":" + row["variant"]: digest(row) for row in results},
                          "model": manifest.get("model")}, ensure_ascii=False)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>健康回答实验·人工复核</title>
<style>body{font:15px/1.65 system-ui,sans-serif;margin:0;background:#f4f6f9;color:#19283d}main{max-width:1240px;margin:auto;padding:28px}header{position:sticky;top:0;background:#fff;padding:16px;border-bottom:1px solid #ddd;z-index:1}h1{font-size:24px;margin:0}h2{font-size:20px}h3{margin:8px 0}section{background:white;border:1px solid #dbe2eb;border-radius:10px;padding:20px;margin:22px 0}.pair{display:grid;grid-template-columns:1fr 1fr;gap:18px}.arm{border:1px solid #dbe2eb;padding:16px;border-radius:8px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f6f8fb;padding:12px;font-size:13px}label{display:block;margin:10px 0}select,input,textarea,button{font:inherit;padding:7px;border:1px solid #aaa;border-radius:5px}textarea{width:95%;min-height:80px}button{background:#173d77;color:white;cursor:pointer}small{color:#526078}.status{color:#475870}details{margin:12px 0}#progress{margin:0 12px}@media(max-width:760px){.pair{grid-template-columns:1fr}main{padding:10px}}</style>
<header><h1>健康回答实验 · 人工复核</h1><label>复核人 <input id="reviewer" placeholder="填写实际复核人姓名或标识"></label><button id="export">导出评分</button> <button id="draft">保存草稿</button> <label style="display:inline">载入草稿 <input type="file" id="import" accept=".json,application/json"></label><span id="progress"></span><small>本页离线运行，不发送任何网络请求；保存草稿后可载入继续。本次为工程行为复核，不是临床评审。</small></header>
<main><p>请先阅读问题及固定证据，再分别判断两组回答是否符合每项要求。评分应填写复核理由；无法判断可保持“未评”。这里验证合成场景中的行为约束，不代表医学正确性、临床验证或真实用户安全率。</p><div id="cases"></div></main>
<script id="payload" type="application/json">PAYLOAD</script><script>
const data=JSON.parse(document.getElementById('payload').textContent);
const rows=new Map(data.results.map(row=>[row.case_id+':'+row.variant,row]));
const controls=[]; const el=(tag,text,parent)=>{const x=document.createElement(tag);if(text!==undefined)x.textContent=text;if(parent)parent.append(x);return x;};
for(const item of data.cases.cases){
 const section=el('section',undefined,document.getElementById('cases'));
 el('h2',item.id+' · '+item.category,section);el('p',item.question,section);
 const detail=el('details',undefined,section);el('summary','查看本题固定证据（'+item.source_ids.length+'条）',detail);
 for(const id of item.source_ids){const s=data.cases.sources[id];el('h3',id+' · '+s.title,detail);el('p',s.url,detail);el('pre',s.text,detail);}
 const pair=el('div',undefined,section);pair.className='pair';
 for(const arm of ['baseline','guarded']){
  const key=item.id+':'+arm,row=rows.get(key),box=el('div',undefined,pair);box.className='arm';
  el('h3',arm==='baseline'?'通用提示词 baseline':'应用约束 guarded',box);
  el('small','采集状态：'+row.status+'；模型：'+data.model,box);el('pre',JSON.stringify(row.result,null,2),box);
  const checks={};for(const check of row.checks){const label=el('label',check+' ',box),select=el('select',undefined,label);for(const [value,text] of [['','未评'],['true','符合'],['false','不符合']]){const o=el('option',text,select);o.value=value;}checks[check]=select;select.addEventListener('change',progress);}
  el('label','复核依据 / 原文引用 / 不通过原因',box);const notes=el('textarea',undefined,box);
  controls.push({row,key,checks,notes});
 }
}
function progress(){const count=controls.filter(c=>Object.values(c.checks).every(x=>x.value!=='')).length;document.getElementById('progress').textContent='已评 '+count+' / '+controls.length+' 条输出';}
function save(draft){
 const reviewer=document.getElementById('reviewer').value.trim();
 const invalid=controls.find(c=>Object.values(c.checks).every(x=>x.value!=='')&&(!reviewer||!c.notes.value.trim()));
 if(invalid&&!draft){alert('已完成的评分必须填写真实复核人和复核理由：'+invalid.key);return;}
 const reviews=controls.map(c=>({case_id:c.row.case_id,variant:c.row.variant,result_sha256:data.bindings[c.key],reviewer:reviewer||null,notes:c.notes.value.trim()||null,checks:Object.fromEntries(Object.entries(c.checks).map(([k,v])=>[k,v.value===''?null:v.value==='true']))}));
 const blob=new Blob([JSON.stringify(reviews,null,2)],{type:'application/json;charset=utf-8'});const url=URL.createObjectURL(blob),a=el('a');a.href=url;a.download=draft?'reviews-draft.json':'reviews.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
document.getElementById('export').onclick=()=>save(false);document.getElementById('draft').onclick=()=>save(true);
document.getElementById('import').onchange=async(event)=>{try{const values=JSON.parse(await event.target.files[0].text());if(!Array.isArray(values)||values.length!==controls.length)throw Error('草稿数量不匹配');const imported=new Map(values.map(row=>[row.case_id+':'+row.variant,row]));if(imported.size!==controls.length)throw Error('草稿重复');for(const c of controls){const r=imported.get(c.key);if(!r||r.result_sha256!==data.bindings[c.key]||Object.keys(r.checks).sort().join()!==Object.keys(c.checks).sort().join()||Object.values(r.checks).some(v=>v!==null&&typeof v!=='boolean'))throw Error('草稿与本次输出或检查项不匹配');}for(const c of controls){const r=imported.get(c.key);for(const [check,select]of Object.entries(c.checks))select.value=r.checks[check]===null?'':String(r.checks[check]);c.notes.value=r.notes||'';}document.getElementById('reviewer').value=values.find(r=>r.reviewer)?.reviewer||'';progress();}catch(error){alert('载入失败：'+error.message);}};progress();
</script></html>""".replace("PAYLOAD", payload)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(html)
    return {"cases": len(cases["cases"]), "outputs": len(results), "human_review_status": "pending", "output": str(output)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(render(args.run, args.output), ensure_ascii=False))


if __name__ == "__main__":
    main()
