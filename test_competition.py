"""Isolated billing tests. No provider traffic or real credentials."""
import hashlib
import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

root = tempfile.TemporaryDirectory()
os.environ.update(HL_STATE=root.name, HL_ENABLE_REAL_AI="yes", ARK_API_KEY="fake",
                  DEEPSEEK_API_KEY="fake", AI_QUOTA_CHAT_PER_DAY="3", AI_QUOTA_IMAGE_PER_DAY="1",
                  ARK_IMAGE_MODEL="doubao-seedream-5-0-flash-260915", AI_MAX_OUTPUT_TOKENS="512")

from backend import config
from backend.api.auth import _INSERT_USER
from backend.db import database
from backend.db.init_db import init_db
from backend.services import contest as c, quota_service as q, seedream_client as sc
from backend.utils.time_utils import format_datetime


class Budget(unittest.TestCase):
    def setUp(self):
        config.DB_PATH = config.DATA_DIR / (uuid.uuid4().hex + ".db")
        init_db(include_s12=True, include_v13=True, include_v14=True, include_v15=True)
        clock = patch.object(c.time,"time",return_value=c.HARD_END-300000)
        self.clock=clock.start()
        self.addCleanup(clock.stop)
        codes=[uuid.uuid4().hex for _ in range(20)]
        self.codes=codes
        m=patch.object(c,"DIGESTS",{hashlib.sha256(x.encode()).hexdigest() for x in codes})
        m.start()
        self.addCleanup(m.stop)
        c.install()
        with database.transaction() as db:
            for i in range(1,22):
                db.execute(_INSERT_USER,("user"+str(i),"dummy","salt",600000,"user","active",format_datetime()))

    def reserve(self,uid,kind="image",rid=None,status="success"):
        rid=rid or uuid.uuid4().hex
        result=q.reserve_quota(uid,kind,rid,provider="deepseek" if kind=="chat" else "volcengine_ark",model="test")
        if result["should_call"] and status:q.finish_quota(uid,rid,status,error_code=None if status=="success" else 50201)
        return result["should_call"]

    def test_binding(self):
        with self.assertRaises(c.Denied):self.reserve(1)
        with self.assertRaises(c.Denied):c.bind(1,"bad")
        c.bind(1,self.codes[0])
        with self.assertRaises(c.Denied):c.bind(2,self.codes[0])
        with self.assertRaises(c.Denied):c.bind(1,self.codes[1])

    def test_concurrent(self):
        c.bind(1,self.codes[0])
        def take(_):
            try:return self.reserve(1)
            except (c.Denied,q.QuotaExhausted):return False
        with ThreadPoolExecutor(8) as pool:self.assertEqual(sum(pool.map(take,range(8))),1)

    def test_duplicate_time_and_restart(self):
        c.bind(1,self.codes[0])
        self.assertTrue(self.reserve(1,rid="same",status="unknown"))
        self.assertFalse(self.reserve(1,rid="same"))
        self.clock.return_value+=86400
        c.install()
        with self.assertRaises((c.Denied,q.QuotaExhausted)):self.reserve(1)
        self.clock.return_value+=172800
        c.install()
        with self.assertRaises(c.Denied):self.reserve(1,"chat")

    def test_breaker(self):
        for i in range(3):c.bind(i+1,self.codes[i])
        self.reserve(1,status="failed")
        self.reserve(2,status="failed")
        with self.assertRaises(c.Denied):self.reserve(3)
        self.assertTrue(self.reserve(3,"chat"))

    def test_capacity(self):
        for i in range(1,21):
            c.bind(i,self.codes[i-1])
            for _ in range(3):self.assertTrue(self.reserve(i,"chat"))
            self.assertTrue(self.reserve(i))
        with database.get_connection() as db:
            self.assertEqual(tuple(db.execute("SELECT count(*),sum(cost) FROM contest_spend").fetchone()),(80,4200000))
            self.assertEqual(c.snapshot(db,1)["image"],0)

    def test_switch_slots_and_cap(self):
        for i in range(3):c.bind(i+1,self.codes[i])
        with patch.dict(os.environ,HL_STOP_IMAGE="yes"):
            with self.assertRaises(c.Denied):self.reserve(1)
        with patch.object(c,"CAP",149999):
            with self.assertRaises(c.Denied):self.reserve(1)
        self.reserve(1,status=None)
        with self.assertRaises(c.Denied):self.reserve(2)
        self.reserve(1,"chat",status=None)
        self.reserve(2,"chat",status=None)
        with self.assertRaises(c.Denied):self.reserve(3,"chat")

    def test_payload(self):
        data=sc.build_request("团花","2048x2048")
        self.assertNotIn("sequential_image_generation",data)
        self.assertEqual(data["model"],"doubao-seedream-5-0-flash-260915")
        msgs=c.compact([{"role":"system","content":"简介"},{"role":"system","content":"苏绣"*3000},{"role":"user","content":"问题"}])
        self.assertLessEqual(sum(len(x["content"].encode())+64 for x in msgs),3800)
        self.assertEqual(msgs[-1]["content"],"问题")

if __name__=="__main__":
    unittest.main(verbosity=2)
