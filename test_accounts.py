"""Run from the repository root with httpx installed. Uses only mock providers."""
import sys,tempfile,os,pathlib,uuid
from unittest.mock import patch
base=pathlib.Path.cwd()
cloud=True
sys.path.insert(0,os.getcwd())
tmp=tempfile.TemporaryDirectory()
os.environ.update(HL_STATE=tmp.name,DEEPSEEK_API_KEY='',ARK_API_KEY='', COOKIE_SECURE='false',
    SMS_ACCESS_KEY_ID='mock',SMS_ACCESS_KEY_SECRET='mock',SMS_TEMPLATE_CODE='mock',SMS_SIGN_NAME='mock')
from backend import config
config.DATA_DIR=pathlib.Path(tmp.name)/'data'
config.DB_PATH=config.DATA_DIR/'app.db'
config.UPLOADS_DIR=pathlib.Path(tmp.name)/'uploads'
from backend.main import app
from backend.services import personal,quota_service as q,chat_service,image_service,seedream_client
from backend.db import database
from fastapi.testclient import TestClient
with TestClient(app,base_url='https://testserver') as c,patch.object(personal,'send_sms') as mock:
    def post(route,**body):
        r=c.post('/api/auth/'+route,json=body).json()
        assert r.get('code')==0,r
        return r['data']
    phone='13900000000'
    post('sms',phone=phone)
    code=mock.call_args.args[1]
    assert c.post('/api/auth/sms',json={'phone':phone}).status_code!=200
    u=post('phone',phone=phone,code=code)
    uid=u['user_id']
    assert c.post('/api/auth/phone',json={'phone':phone,'code':code}).json()['code']
    key='test-private-key-7890'
    for provider in ['ark','deepseek']:
        post('key',provider=provider,action='save',key=key)
        assert personal.load(uid,provider)==key
    response=c.get('/api/auth/account')
    assert key not in response.text and '7890' in response.text,response.text
    assert key.encode() not in config.DB_PATH.read_bytes()
    assert c.get('/api/ai/quota').json()['data']['chat']['personal']
    def fake(*args,**kwargs):
        assert kwargs['api_key']==key
        return '剪纸是一种民间艺术。'
    chat_service.answer(uid,'剪纸是什么？',client=fake)
    def reject(*args,**kwargs):
        assert kwargs['api_key']==key
        raise seedream_client.NotConfigured('test')
    try:image_service.generate(uid,'剪纸',client=reject)
    except seedream_client.NotConfigured:pass
    else:raise AssertionError()
    assert q.get_quota_snapshot(uid)['chat']['used']==0
    if cloud:
        with database.get_connection() as db:
            assert db.execute("select count(*) from contest_spend").fetchone()[0]==0
    post('key',provider='ark',action='disable')
    assert personal.load(uid,'ark') is None
    post('key',provider='ark',action='enable')
    assert personal.load(uid,'ark')==key
    post('key',provider='ark',action='delete')
    assert personal.load(uid,'ark') is None
    post('logout')
    other=post('register',username='test_user',password='test-pass-123')
    assert not c.get('/api/auth/account').json()['data']['keys']
    phone='13800000000'
    post('sms',phone=phone,bind=True)
    post('phone',phone=phone,bind=True,code=mock.call_args.args[1])
    post('logout')
    post('sms',phone=phone)
    assert post('phone',phone=phone,code=mock.call_args.args[1])['user_id']==other['user_id']
    print('PASS',cloud)
