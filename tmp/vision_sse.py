import base64, json, re, urllib.request
KEY="sk-0dddcda1e8150468-oj7pqk-44d2be24"; URL="http://127.0.0.1:20128/v1/chat/completions"
f=r"D:\Downloads\screenshot-2026-12-08-23-15-44.png"
b64=base64.b64encode(open(f,'rb').read()).decode()
body={"model":"openrouter/nvidia/nemotron-3.5-super-vl:free","max_tokens":800,"stream":True,"messages":[{"role":"user","content":[{"type":"text","text":"Describe this dashboard screenshot in detail: which page, layout, every UI component (cards, KPI tiles, charts with type, buttons, toggles, badges, tables, tabs), verbatim labels where readable, colors/design language."},{"type":"image_url","image_url":{"url":f"data:image/png;base64,{b64}"}}]}]}
req=urllib.request.Request(URL,data=json.dumps(body).encode(),headers={"Authorization":f"Bearer {KEY}","Content-Type":"application/json"})
txt=[]
with urllib.request.urlopen(req,timeout=180) as r:
    for line in r:
        line=line.decode('utf-8','replace').strip()
        if not line.startswith('data:'): continue
        d=line[5:].strip()
        if d=='[DONE]': break
        try:
            j=json.loads(d); c=j["choices"][0].get("delta",{}).get("content")
            if c: txt.append(c)
        except Exception: pass
print("".join(txt)[:3000])
