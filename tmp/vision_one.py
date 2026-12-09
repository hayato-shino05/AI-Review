import base64, json, sys, urllib.request
KEY="sk-0dddcda1e8150468-oj7pqk-44d2be24"; URL="http://127.0.0.1:20128/v1/chat/completions"
f=r"D:\Downloads\screenshot-2026-12-08-23-15-44.png"
b64=base64.b64encode(open(f,'rb').read()).decode()
for model in ["cl/qwen/qwen3-vl-32b-instruct","openrouter/nvidia/nemotron-3.5-super-vl:free","cl/nvidia/nemotron-3.5-super-vl","cl/qwen/qwen3-vl-8b-instruct"]:
    body={"model":model,"max_tokens":300,"messages":[{"role":"user","content":[{"type":"text","text":"What UI page is this screenshot? List the main components and chart types visible. Be brief."},{"type":"image_url","image_url":{"url":f"data:image/png;base64,{b64}"}}]}]}
    req=urllib.request.Request(URL,data=json.dumps(body).encode(),headers={"Authorization":f"Bearer {KEY}","Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=120) as r: resp=json.load(r)
        print("MODEL",model,"->",resp["choices"][0]["message"]["content"][:400]); break
    except Exception as e:
        print("MODEL",model,"ERR",e)
