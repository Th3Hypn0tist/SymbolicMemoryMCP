"""Atomic session initialization regression tests."""
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import server


class AtomicSessionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db=patch.object(server,"DB_PATH",str(Path(tmp.name)/"test.db"))
        db.start()
        self.addCleanup(db.stop)
        server.init_db()
        self.root="MCP#:SM:Test:Session"
        self.args={"symbol":self.root,"task":"task body","handover":json.dumps({"revision":0})}

    def call(self):
        return server.call("memory_create_session",self.args)

    def test_create_and_duplicate(self):
        self.assertEqual(self.call()["status"],"created")
        self.assertEqual(server.read_memory(self.root+":task")["text"],self.args["task"])
        self.assertEqual(server.read_memory(self.root+":handover")["text"],self.args["handover"])
        with self.assertRaisesRegex(ValueError,"ALREADY_EXISTS"): self.call()

    def test_rollback_on_second_insert(self):
        with sqlite3.connect(server.DB_PATH) as c:
            c.execute("""CREATE TRIGGER reject_handover BEFORE INSERT ON texts
                       WHEN NEW.symbol LIKE '%:handover'
                       BEGIN SELECT RAISE(ABORT,'test failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError): self.call()
        with sqlite3.connect(server.DB_PATH) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM texts").fetchone()[0],0)

    def test_alias_denial(self):
        with sqlite3.connect(server.DB_PATH) as c:
            c.execute("INSERT INTO aliases(alias,symbol) VALUES (?,?)",
                      (server.key(self.root+":task"),"Other:Target"))
        with self.assertRaisesRegex(ValueError,"ALIAS_NOT_ALLOWED"): self.call()
        with sqlite3.connect(server.DB_PATH) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM texts").fetchone()[0],0)

    def test_competing_creates(self):
        def attempt(_):
            try: return self.call()["status"]
            except ValueError as exc: return str(exc)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(attempt,range(2))),["created","ALREADY_EXISTS"])


if __name__=="__main__":
    unittest.main()
