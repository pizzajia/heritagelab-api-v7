import os,sys,signal,subprocess,time
from pathlib import Path
def main():
    local=os.name=="nt"
    if not local and os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")!="/state":
        sys.exit("Mount persistent volume at /state before deployment")
    root=Path(os.environ["HL_LOCAL_STATE"] if local else "/state")/"heritage"
    root.mkdir(parents=True,exist_ok=True)
    if not local and os.getuid()==0:
        os.chown(root,10001,10001)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
    for name in ("data","uploads"):
        (root/name).mkdir(exist_ok=True)
    port=int(os.environ["PORT"])
    internal=18001 if port!=18001 else 18002
    os.environ.update(HL_STATE=str(root),COOKIE_SECURE="true",HERITAGE_DATA_SOURCE="sqlite")
    # Competition provider, feature and output limits cannot be raised by the web client.
    os.environ.setdefault("ARK_IMAGE_TIMEOUT_SECONDS", "300")
    os.environ.update(AI_QUOTA_CHAT_PER_DAY="5", AI_QUOTA_IMAGE_PER_DAY="5",
                      AI_MAX_OUTPUT_TOKENS="512", DEEPSEEK_THINKING_MODE="disabled",
                      DEEPSEEK_MODEL="deepseek-flash", DEEPSEEK_BASE_URL="https://api.deepseek.com",
                      ARK_IMAGE_MODEL="doubao-seedream-5-0-flash-260915",
                      ARK_BASE_URL="https://ark.cn-beijing.volces.com/api/v3",
                      ARK_IMAGE_RESPONSE_FORMAT="url", ARK_PAPERCUT_VISION_MODEL="")
    if os.getenv("HL_ENABLE_REAL_AI")!="yes":
        for k in ("DEEPSEEK_API_KEY","ARK_API_KEY"):os.environ.pop(k,None)
    if not local:
        os.environ["HL_PUBLIC_COVER_ORIGIN"]="https://heritagelab-api-v7-production.up.railway.app"
    first_admin=os.environ.pop("HL_FIRST_ADMIN", "")
    base=[sys.executable,"-B"]
    subprocess.run(base+["init_public_data.py","--db",str(root/"data/app.db")],check=True)
    if first_admin and not local:
        from backend.db.bootstrap_admin import run_bootstrap
        from backend.db import database
        with database.get_connection() as db:
            existing = db.execute("SELECT 1 FROM user WHERE role='admin' LIMIT 1").fetchone()
        if not existing:
            username, _, password = first_admin.partition(":")
            if len(password) >= 24 and username:
                result = run_bootstrap(input_fn=lambda _:username, getpass_fn=lambda _:password)
                print("Admin bootstrap status", result)
            password = None
        first_admin = None
    cmd=base+["-m","uvicorn"]
    procs=[]
    def stop(*args):raise SystemExit(0)
    signal.signal(signal.SIGTERM,stop)
    try:
        procs.append(subprocess.Popen(cmd+["backend.main:app","--host","127.0.0.1","--port",str(internal),"--no-access-log"]))
        env={k:v for k,v in os.environ.items() if k in ("SYSTEMROOT","SystemRoot","PATH","TEMP","TMP","PYTHONUTF8","CORS_ALLOW_ORIGINS","PYTHONDONTWRITEBYTECODE")}
        env.update(UPSTREAM=f"http://127.0.0.1:{internal}",BLOCK_ADMIN="1",GW_READ_TIMEOUT="330")
        if not local:
            env["ADMIN_HTTPS_HOST"]="heritagelab-api-v7-production.up.railway.app"
        procs.append(subprocess.Popen(cmd+["adapter.gateway:app","--host","127.0.0.1" if local else "0.0.0.0","--port",str(port),"--no-access-log"],env=env))
        while all(p.poll() is None for p in procs):
            if local and (root/"stop.local").exists():return
            time.sleep(.4)
        raise SystemExit(1)
    finally:
        for p in procs:
            if p.poll() is None:p.terminate()
        for p in procs:
            try:p.wait(8)
            except subprocess.TimeoutExpired:p.kill()
if __name__=="__main__":main()
