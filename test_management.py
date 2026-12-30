"""Loopback integration check with a fresh isolated database and no AI keys."""
import os,sys,subprocess,tempfile,secrets,time,http.client,threading,socket,json
from pathlib import Path
from http.cookies import SimpleCookie
sys.path.insert(0,os.getcwd())
import uvicorn

def sock():
    s=socket.socket()
    s.bind(("127.0.0.1",0))
    return s

def run(app,s):
    uvicorn.Server(uvicorn.Config(app,log_level="critical",access_log=False)).run(sockets=[s])

with tempfile.TemporaryDirectory() as tmp:
    internal,external=sock(),sock()
    os.environ.update(HL_STATE=tmp,COOKIE_SECURE="true",HL_ENABLE_REAL_AI="no",
        ADMIN_HTTPS_HOST="owner.example",CORS_ALLOW_ORIGINS="https://site.example",
        UPSTREAM="http://127.0.0.1:"+str(internal.getsockname()[1]))
    subprocess.run([sys.executable,"-B","init_public_data.py","--db",str(Path(tmp)/"data/app.db")],check=True,stdout=subprocess.DEVNULL)
    from backend.db.bootstrap_admin import run_bootstrap
    pw=secrets.token_urlsafe(28)
    assert run_bootstrap(input_fn=lambda _:"isolated_admin",getpass_fn=lambda _:pw)==0
    from backend.main import app
    from adapter.gateway import app as gateway
    for a,s in [(app,internal),(gateway,external)]:
        threading.Thread(target=run,args=(a,s),daemon=True).start()
    time.sleep(1)
    def req(path,body=None,cookie="",origin="https://owner.example",extra=None):
        conn=http.client.HTTPConnection("127.0.0.1",external.getsockname()[1],timeout=8)
        headers={"Host":"owner.example","Origin":origin,"Cookie":cookie,"Content-Type":"application/json"}
        headers.update(extra or {})
        conn.request("POST" if body is not None else "GET",path,json.dumps(body) if body is not None else None,headers)
        r=conn.getresponse()
        data=r.read()
        conn.close()
        print(path,r.status)
        return r,data
    assert req("/admin/login.html")[0].status==200
    assert req("/api/admin/overview")[0].status==401
    assert req("/api/admin/auth/login",{},origin="https://site.example")[0].status==403
    login=dict(username="isolated_admin",password=pw)
    assert req("/api/auth/login",login,origin="https://site.example")[0].status==401
    r,body=req("/api/admin/auth/login",login)
    assert r.status==200,body[:75]
    cookies=SimpleCookie()
    for k,v in r.getheaders():
        if k.lower()=="set-cookie":cookies.load(v)
    assert cookies["admin_session"]["httponly"] and cookies["admin_session"]["secure"]
    assert cookies["admin_session"]["path"]=="/api/admin"
    cookie="; ".join(k+"="+v.value for k,v in cookies.items())
    assert req("/api/admin/overview",cookie=cookie)[0].status==200
    assert req("/api/admin/auth/logout",{},cookie)[0].status!=200
    h={"X-Admin-Context":json.loads(body)["data"]["session_context"],"X-CSRF-Token":cookies["admin_csrf"].value}
    assert req("/api/admin/auth/logout",{},cookie,extra=h)[0].status==200
    assert req("/api/admin/overview",cookie=cookie)[0].status==401
    print("PASS")

