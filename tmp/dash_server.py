import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pr_agent.servers import dashboard

app = FastAPI()
app.include_router(dashboard.router)
app.mount("/dashboard", StaticFiles(directory="web", html=True), name="dashboard")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=3100, loop="asyncio", http="h11")
