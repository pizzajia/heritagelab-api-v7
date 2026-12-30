"""Isolated billing tests. No provider traffic or real credentials."""
import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

root = tempfile.TemporaryDirectory()
os.environ.update(HL_STATE=root.name, HL_ENABLE_REAL_AI="yes", ARK_API_KEY="fake",
                  DEEPSEEK_API_KEY="fake", AI_QUOTA_CHAT_PER_DAY="5", AI_QUOTA_IMAGE_PER_DAY="5",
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
        clock = patch.object(c.time,"time",return_value=1798500000)
        self.clock=clock.start()
        self.addCleanup(clock.stop)
        c.install()
        with database.transaction() as db:
            for i in range(1,22):
                db.execute(_INSERT_USER,("user"+str(i),"dummy","salt",600000,"user","active",format_datetime()))

    def reserve(self,uid,kind="image",rid=None,status="success"):
        rid=rid or uuid.uuid4().hex
        result=q.reserve_quota(uid,kind,rid,provider="deepseek" if kind=="chat" else "volcengine_ark",model="test")
        if result["should_call"] and status:q.finish_quota(uid,rid,status,error_code=None if status=="success" else 50201)
        return result["should_call"]

    def test_image_limit_is_not_admin_error(self):
        from backend.api.image import generate_image, ImageRequest
        from types import SimpleNamespace
        from backend.utils.response import fail
        import json
        with patch("backend.api.image.image_service.generate", side_effect=c.Denied("quota")):
            response = generate_image(ImageRequest(), SimpleNamespace(client=None), SimpleNamespace(user_id=1))
        self.assertEqual(response.status_code, 429)
        self.assertEqual(json.loads(response.body)["code"], 42902)
        self.assertEqual(json.loads(response.body)["message"], "quota")
        self.assertEqual(fail(40303).status_code, 403)

    def test_result(self):
        from backend.api.image import image_result
        from types import SimpleNamespace
        import json
        rid = uuid.uuid4().hex
        self.reserve(1, rid=rid, status=None)
        user = SimpleNamespace(user_id=1)
        self.assertEqual(image_result(rid, SimpleNamespace(user_id=2)).status_code, 404)
        self.assertEqual(json.loads(image_result(rid,user).body)["data"]["status"], "pending")
        q.finish_quota(1,rid,"unknown",error_code=50402)
        self.assertEqual(json.loads(image_result(rid,user).body)["data"]["status"], "unknown")

    def test_concurrent(self):
        def take(_):
            try:return self.reserve(1)
            except (c.Denied,q.QuotaExhausted):return False
        with ThreadPoolExecutor(8) as pool:self.assertEqual(sum(pool.map(take,range(8))),5)

    def test_duplicate_time_and_restart(self):
        self.assertTrue(self.reserve(1,rid="same",status="unknown"))
        self.assertFalse(self.reserve(1,rid="same"))
        self.clock.return_value+=86400
        c.install()
        self.assertTrue(self.reserve(1))
        self.clock.return_value+=365*86400
        c.install()
        self.assertTrue(self.reserve(1,"chat"))
        self.assertTrue(self.reserve(1,"image"))
        with database.get_connection() as db:
            info=c.snapshot(db,1)
            self.assertTrue(info["active"])
            self.assertIsNone(info["ends_at"])
            self.assertEqual(db.execute("SELECT sum(cost) FROM contest_spend").fetchone()[0],470000)

    def test_daily_limits(self):
        from datetime import timedelta
        for feature in ("chat", "image"):
            for _ in range(5):
                self.assertTrue(self.reserve(1,feature))
            with self.assertRaises(q.QuotaExhausted):
                self.reserve(1,feature)
        today = q.time_utils.now_cn()
        for feature in ("chat", "image"):
            self.assertEqual(q.get_quota_snapshot(1,moment=today)[feature], dict(limit=5,used=5,remaining=0,available=0,service_message=""))
            self.assertEqual(q.get_quota_snapshot(1,moment=today+timedelta(days=1))[feature]["remaining"],5)
        with database.get_connection() as db:
            self.assertEqual(db.execute("SELECT SUM(cost) FROM contest_spend").fetchone()[0],850000)

    def test_personal_remaining_while_paused(self):
        self.reserve(1,status="unknown")
        self.reserve(2,status="unknown")
        data=q.get_quota_snapshot(1)
        item=data["image"]
        self.assertEqual((item["used"],item["remaining"],item["available"]),(1,4,0))
        self.assertEqual(data["chat"]["available"],5)
        with self.assertRaisesRegex(c.Denied,"全站生图"):
            self.reserve(1)
        self.assertEqual(q.get_quota_snapshot(1),data)

    def test_breaker(self):
        self.reserve(1,status="failed")
        self.reserve(2,status="failed")
        c.install()
        item=q.get_quota_snapshot(3)["image"]
        self.assertEqual((item["used"],item["remaining"],item["available"]),(0,5,0))
        self.assertIn("暂时停用",item["service_message"])
        with self.assertRaises(c.Denied):self.reserve(3)
        self.assertTrue(self.reserve(3,"chat"))

    def test_capacity(self):
        for i in range(1,21):
            for _ in range(3):self.assertTrue(self.reserve(i,"chat"))
            self.assertTrue(self.reserve(i))
        self.clock.return_value+=365*86400
        c.install()
        with database.get_connection() as db:
            self.assertFalse(c.snapshot(db,21)["active"])
        with self.assertRaises(c.Denied):self.reserve(21)
        with self.assertRaises(c.Denied):self.reserve(21,"chat")
        with database.get_connection() as db:
            self.assertEqual(tuple(db.execute("SELECT count(*),sum(cost) FROM contest_spend").fetchone()),(80,4200000))
            self.assertEqual(c.snapshot(db,1)["image"],0)
        item=q.get_quota_snapshot(21)["image"]
        self.assertEqual((item["remaining"],item["available"]),(5,0))
        self.assertIn("全站",item["service_message"])

    def test_budget_without_type_limits(self):
        with patch.object(c,"CAP",170000):
            self.assertTrue(self.reserve(1,"image"))
            with self.assertRaises(c.Denied):self.reserve(2,"image")
            self.assertTrue(self.reserve(2,"chat"))
            c.install()
            for kind in ("image","chat"):
                with self.assertRaises(c.Denied):self.reserve(3,kind)

    def test_switch_slots_and_cap(self):
        with patch.dict(os.environ,HL_STOP_IMAGE="yes"):
            with self.assertRaises(c.Denied):self.reserve(1)
        with patch.object(c,"CAP",149999):
            with self.assertRaises(c.Denied):self.reserve(1)
        self.reserve(1,status=None)
        with self.assertRaises(c.Denied):self.reserve(2)
        self.reserve(1,"chat",status=None)
        self.reserve(2,"chat",status=None)
        with self.assertRaises(c.Denied):self.reserve(3,"chat")

    def test_url_image(self):
        from backend.services import image_storage
        body=sc.build_request("test","2048x2048",response_format="url")
        self.assertEqual((body["response_format"],body["output_format"]),("url","jpeg"))
        with self.assertRaises(image_storage.StorageError):
            image_storage.fetch_image_url("http://localhost/img")

    def test_public_answer(self):
        from backend.services import chat_service as cs
        raw="一、竹编\n\n类别为传统美术。\n\n二、资料待核实内容\n\n更早的省级名录批次与传承谱系。\n\n三、说明\n建议回查。"
        self.assertEqual(cs.public_reply(raw),"一、竹编\n\n类别为传统美术。")
        self.assertNotIn("传承谱系",cs.public_reply("传承谱系尚未获得官方确认。"))
        self.assertNotIn("待核实",cs.SYSTEM_PROMPT)
        with patch.object(cs,"_item_detail",return_value={"name":"竹编","source":"来源甲。待核实：传承谱系。"}):
            context,pending=cs.build_context([{"id":12}])
            self.assertFalse(pending)
            self.assertIn("来源甲",context)
            self.assertNotIn("传承谱系",context)

    def test_payload(self):
        data=sc.build_request("团花","2048x2048")
        self.assertNotIn("sequential_image_generation",data)
        self.assertEqual(data["model"],"doubao-seedream-5-0-flash-260915")
        msgs=c.compact([{"role":"system","content":"简介"},{"role":"system","content":"苏绣"*3000},{"role":"user","content":"问题"}])
        self.assertLessEqual(sum(len(x["content"].encode())+64 for x in msgs),3800)
        self.assertEqual(msgs[-1]["content"],"问题")

if __name__=="__main__":
    unittest.main(verbosity=2)
