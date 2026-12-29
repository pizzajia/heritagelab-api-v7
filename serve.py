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
    if os.getenv("HL_ENABLE_REAL_AI")!="yes":
        for k in ("DEEPSEEK_API_KEY","ARK_API_KEY"):os.environ.pop(k,None)
    base=[sys.executable,"-B"]
    subprocess.run(base+["init_public_data.py","--db",str(root/"data/app.db")],check=True)
    cmd=base+["-m","uvicorn"]
    procs=[]
    def stop(*args):raise SystemExit(0)
    signal.signal(signal.SIGTERM,stop)
    try:
        procs.append(subprocess.Popen(cmd+["backend.main:app","--host","127.0.0.1","--port",str(internal),"--no-access-log"]))
        env={k:v for k,v in os.environ.items() if k in ("SYSTEMROOT","SystemRoot","PATH","TEMP","TMP","PYTHONUTF8","CORS_ALLOW_ORIGINS","PYTHONDONTWRITEBYTECODE")}
        env.update(UPSTREAM=f"http://127.0.0.1:{internal}",BLOCK_ADMIN="1",GW_READ_TIMEOUT="180")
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
