"""Isolated regression tests. Only synthetic identities, offline PowerShell and fake proxies."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

import test_proxy_manager as fixtures

pm = fixtures.pm
guide = pm.onboarding
SID = "d1be9f40-c3db-4dfa-b8b0-312377efeed2"


class GuideTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.ManagerTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tearDown)
        self.m = fixture.manager
        self.root = self.m.root
        self.project = self.root / "样例 & demo"
        self.project.mkdir()
        self.home = self.root / ".codex"
        self.home.mkdir()
        (self.home / "config.toml").write_text('model_provider = "example"')
        self.entry = next(e for e in self.m.model()["entries"] if e.get("launchKey"))
        self.reg = {"agent":"codex", "home":str(self.home)}

    def action(self, operation, **kwargs):
        return self.m.onboarding_action(dict(revision=self.m.revision(), operation=operation, **kwargs))

    def record(self):
        env = self.action("register", profiles=[self.reg])["ids"][0]
        ref = f"{pm.AGENT_SCRIPT_DIRECTORY}/desk-{self.entry['launchKey']}-{env}"
        row = {"id":"a"*32, "alias":'Demo / "project"', "profile":["codex",str(self.home)],
               "closed": True, "file":ref, "cwd":str(self.project), "arguments":'--model "example model"'}
        self.m.agent_windows.managed[row["id"]] = row
        return row

    def test_native_discovery_and_atomic_register(self):
        with patch.dict(os.environ, {"CODEX_HOME":str(self.home)}), patch.object(Path, "home",return_value=self.root):
            found=self.action("discover")
        self.assertEqual([p["agent"] for p in found["profiles"]],["codex"])
        other=self.root / ".claude"
        other.mkdir()
        (other/"settings.json").write_text('{"model":"example"}')
        with self.assertRaisesRegex(pm.ManagerError,"environment_directory_changed"):
            self.action("register",profiles=[self.reg,{"home":str(other),"agent":"codex"}])
        self.assertFalse(self.m.read_agent_catalog()["environments"])
        ids=self.action("register",profiles=[self.reg,{"home":str(other),"agent":"claude"}])["ids"]
        for identifier in ids:
            _, launcher=self.m.direct_launcher(f"{pm.AGENT_SCRIPT_DIRECTORY}/desk-{self.entry['launchKey']}-{identifier}")
            self.assertIn("-NativeAgentLogin",launcher[2])
            self.assertNotIn("-IsolateAgentLogin",launcher[2])
            self.assertNotIn("BROWSER=",launcher[2])
        self.assertEqual((self.home/"config.toml").read_text(),'model_provider = "example"')

    def test_normal_registration_uses_existing_provider(self):
        result=self.m.manage_agent_environment(dict(operation="register",source="directory",path=str(self.home),
            expectedAgent="codex",expectedHome=str(self.home),revision=self.m.revision()))
        self.assertTrue(self.m.read_agent_catalog()["environments"][result["id"]]["native"])

    def test_discovery_and_resume_guards(self):
        index=self.home/"state_5.sqlite"
        db=sqlite3.connect(index)
        db.execute("CREATE TABLE threads(id TEXT,title TEXT,cwd TEXT,updated_at INTEGER,archived INTEGER)")
        db.execute("INSERT INTO threads VALUES(?,?,?,?,0)",(SID,"Hello",str(self.project),1234))
        db.commit()
        db.close()
        self.assertEqual(guide.sessions("codex",str(self.home))[0]["title"],"Hello")
        with patch.object(guide,"installed",return_value=True), patch.object(self.m,"session_activity") as activity:
            activity.return_value="unknown"
            args={"sid":SID,"cwd":str(self.project)}
            launcher=("codex",str(self.home),"")
            with self.assertRaisesRegex(pm.ManagerError,"guide_session_busy"):
                self.m.guided_launch(args,launcher)
            activity.return_value="free"
            self.assertEqual(self.m.guided_launch(args,launcher)["launchArgs"],["resume",SID])
            for bad in (dict(args,cwd=str(self.root)),dict(args,sid="bad"),dict(args,sid="1"*36)):
                with self.assertRaises(pm.ManagerError):
                    self.m.guided_launch(bad,launcher)
        folder=self.root/"projects"/"demo"
        folder.mkdir(parents=True)
        (folder/(SID+".jsonl")).write_text(json.dumps({"type":"user","sessionId":SID,"cwd":str(self.project),
                                                        "message":{"content":"Question"}}))
        self.assertEqual(guide.sessions("claude",str(self.root))[0]["title"],"Question")

    def test_handoff_is_data_only(self):
        (self.root/guide.HANDOFF).write_text(json.dumps({"agent":"codex","home":str(self.home),
            "cwd":str(self.project),"sid":SID,"arguments":"--unsafe","token":"do-not-transfer"}))
        self.assertEqual(set(guide.read_handoff(self.root)),{"agent","home","cwd","sid"})
        self.action("dismiss")
        self.assertFalse(guide.has_handoff(self.root))

    def test_export_preview_conflict_and_no_overwrite(self):
        row=self.record()
        plan=self.action("export-preview", id=row["id"])
        self.assertFalse(Path(plan["path"]).exists())
        row["arguments"]="resume "+SID
        with self.assertRaisesRegex(pm.ManagerError,"terminal_record_changed"):
            self.action("export",id=row["id"],preview=plan["preview"])
        plan=self.action("export-preview", id=row["id"])
        data=self.action("export",id=row["id"],preview=plan["preview"])
        content=Path(data["path"]).read_text("ascii")
        self.assertNotIn("fixture-password",content)
        self.assertNotIn(SID,content)
        self.assertIn("-VerifySocks",content)
        token=re.search(r"-DeskLaunchBase64 (\S+)",content)[1]
        payload=json.loads(base64.b64decode(token))
        self.assertEqual(payload["launchArgs"],["resume",SID])
        self.assertEqual(payload["cwd"],str(self.project))
        self.assertNotEqual(self.action("export-preview",id=row["id"])["path"],data["path"])
        with self.assertRaisesRegex(pm.ManagerError,"terminal_record_changed"):
            self.action("export",id=row["id"],preview=plan["preview"])

    @unittest.skipUnless(os.name=="nt","Windows PowerShell")
    def test_export_powershell_offline(self):
        row=self.record()
        plan=self.action("export-preview",id=row["id"])
        self.action("export",id=row["id"],preview=plan["preview"])
        bat=Path(plan["path"]).read_text("ascii")
        args=bat.split('use-proxy-new.ps1"',1)[1].splitlines()[0].strip()
        args=args.replace('"%~dp0..\\start-chain-new.bat"', "'disabled'")
        # Stub both port and HTTPS calls. Never start a real proxy or CLI.
        script=(self.root/"use-proxy-new.ps1").read_text("utf-8-sig")
        stubs="""
function Test-ProxyPort { return $true }
function Get-ProxyExitIp { return $ExpectedExitIp }
function Invoke-ProxyRequest { throw 'offline' }
function codex {
    $result=@{cwd=$PWD.Path;home=$env:CODEX_HOME;args=$args;provider=$env:OPENAI_BASE_URL}
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'called.json'), ($result|ConvertTo-Json))
}
"""
        (self.root/"use-proxy-new.ps1").write_text(script.replace("$proxyUrlHost = $ProxyHost",stubs+"$proxyUrlHost = $ProxyHost"),"utf-8-sig")
        shutil.copyfile(pm.ROOT/"agent-window-session.ps1",self.root/"agent-window-session.ps1")
        def invoke():
            return subprocess.run(["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-Command",
                                   "& .\\use-proxy-new.ps1 "+args], cwd=self.root,timeout=12,
                                  env=dict(os.environ,OPENAI_BASE_URL="https://test.invalid"),capture_output=True)
        out=self.root/"called.json"
        result=invoke()
        self.assertTrue(out.is_file(),(result.stdout,result.stderr))
        saved=json.loads(out.read_text("utf-8-sig"))
        self.assertEqual(saved["args"],["--model","example model"])
        self.assertEqual(saved["cwd"],str(self.project))
        self.assertEqual(saved["home"],str(self.home))
        self.assertEqual(saved["provider"],"https://test.invalid")
        out.unlink()
        (self.root/pm.CONFIG).write_text('{"outbounds":[]}')
        self.assertIn(b"Node changed",invoke().stdout)
        self.assertFalse(out.exists())


if __name__=="__main__":
    unittest.main()
