import base64, json, os, urllib.request
KEY="sk-0dddcda1e8150468-oj7pqk-44d2be24"; URL="http://127.0.0.1:20128/v1/chat/completions"
MODEL="openrouter/nvidia/nemotron-3.5-super-vl:free"
files=[
 r"C:\Users\ADMIN\AppData\Local\Temp\orca-paste-1796746429053-f01d600d-bc22-4aae-abc5-ebe5f62b42f6.png",
 r"D:\Downloads\screenshot-2026-12-08-23-14-01.png",
 r"D:\Downloads\screenshot-2026-12-08-23-14-37.png",
 r"D:\Downloads\screenshot-2026-12-08-23-14-46.png",
 r"D:\Downloads\screenshot-2026-12-08-23-14-56.png",
 r"D:\Downloads\screenshot-2026-12-08-23-15-44.png",
 r"D:\Downloads\screenshot-2026-12-08-23-16-00.png",
 r"D:\Downloads\screenshot-2026-12-08-23-16-18.png",
 r"D:\Downloads\screenshot-2026-12-08-23-16-41.png",
 r"D:\Downloads\screenshot-2026-12-08-23-17-30.png",
 r"D:\Downloads\screenshot-2026-12-08-23-17-43.png",
 r"D:\Downloads\screenshot-2026-12-08-23-18-18.png",
]
PROMPT="""This is a screenshot of the Cubic AI code-review product dashboard (dark theme). Describe in detail:
1. Which page/route (check top nav: Dashboard, AI review, Analytics, Wiki, Codebase scan, Pull requests).
2. Layout structure.
3. Every distinct UI component: cards, KPI tiles, charts (name chart type: line/bar/donut/area?), buttons, toggles, badges, tabs, tables, progress bars — with their verbatim labels/text where readable.
4. Design language details: colors, density, card styling, borders.
Be exhaustive."""
out=open(r"D:\Github-Project\AI-Review\tmp\cubic_vision_report.md","w",encoding="utf-8")
for f in files:
    b64=base64.b64encode(open(f,'rb').read()).decode()
    body={"model":MODEL,"max_tokens":2000,"messages":[{"role":"user","content":[{"type":"text","text":PROMPT},{"type":"image_url","image_url":{"url":f"data:image/png;base64,{b64}"}}]}]}
    req=urllib.request.Request(URL,data=json.dumps(body).encode(),headers={"Authorization":f"Bearer {KEY}","Content-Type":"application/json"})
    out.write(f"\n\n===== {os.path.basename(f)} =====\n"); out.flush()
    try:
        raw=urllib.request.urlopen(req,timeout=280).read().decode('utf-8','replace')
        i,j=raw.find('{'),raw.rfind('}')
        resp=json.loads(raw[i:j+1])
        m=resp["choices"][0]["message"]
        txt=m.get("content") or ""
        if not txt.strip(): txt="[empty content; reasoning_len=%d]"%len(m.get("reasoning_content") or "")
        out.write(txt); print("done",os.path.basename(f),flush=True)
    except Exception as e:
        out.write(f"ERROR: {e}\nRAW: {raw[:300]}"); print("ERR",os.path.basename(f),e,flush=True)
out.close(); print("ALL DONE")
