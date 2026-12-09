import base64, json, urllib.request
KEY="sk-0dddcda1e8150468-oj7pqk-44d2be24"; URL="http://127.0.0.1:20128/v1/chat/completions"
f=r"D:\Downloads\screenshot-2026-12-08-23-15-44.png"
b64=base64.b64encode(open(f,'rb').read()).decode()
body={"model":"openrouter/nvidia/nemotron-3.5-super-vl:free","max_tokens":1500,"messages":[{"role":"user","content":[{"type":"text","text":"Describe this dashboard screenshot in detail: which page, layout, every UI component (cards, KPI tiles, charts with type, buttons, toggles, badges, tables, tabs), verbatim labels where readable, colors/design language."},{"type":"image_url","image_url":{"url":f"data:image/png;base64,{b64}"}}]}]}
req=urllib.request.Request(URL,data=json.dumps(body).encode(),headers={"Authorization":f"Bearer {KEY}","Content-Type":"application/json"})
raw=urllib.request.urlopen(req,timeout=240).read().decode('utf-8','replace')
print(raw[:200])
try:
    j=json.loads(raw); m=j["choices"][0]["message"]
    print("CONTENT:", (m.get("content") or "")[:3000])
    print("REASONING:", (m.get("reasoning_content") or "")[:500])
except Exception as e:
    print("PARSE ERR", e); print(raw[:1500])
