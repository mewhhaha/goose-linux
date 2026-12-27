"""Independent byte map and real source mutations. Takes one or more wtime roots."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build


ROOTS = []


class PrivateContext(unittest.TestCase):
    def test_abi(self):
        self.assertEqual(build.ENV_LIMIT, 56)
        self.assertEqual(build.PRIVATE_CONTEXT, (
            ("GL_STATE", 840, 8), ("GL_STARTUP_PTR", 848, 8),
            ("GL_WORKER_LEN", 856, 8), ("GL_WORKER_INDEX", 864, 8),
            ("GL_HTTPS_VDSO", 872, 8), ("GL_HTTPS_SCRATCH", 880, 8),
            ("GL_RESERVED", 888, 16), ("GL_FEATURES", 1008, 8),
            ("GL_REGISTRY", 1016, 8)))

    def test_december_collision(self):
        claims = tuple((name, 1000 if name == "GL_HTTPS_SCRATCH" else offset, size)
                       for name, offset, size in build.PRIVATE_CONTEXT)
        with self.assertRaisesRegex(SystemExit, "overlap at byte 1000 for GL_HTTPS_SCRATCH"):
            build.private_constants(claims)

    def test_worker_word_swaps(self):
        # The same bytes remain occupied, but scheduler.goose writes relative
        # to GL_STATE and would still use +8, +16 and +24.
        for worker in (840, 848, 856, 864):
            swap = {worker: 880, 880: worker}
            claims = [(name, swap.get(start, start), size)
                      for name, start, size in build.PRIVATE_CONTEXT]
            with self.subTest(worker=worker), self.assertRaisesRegex(SystemExit, "gl_runtime"):
                build.private_constants(claims)

    def test_inline_uses(self):
        frame = '''else if name == "gl_runtime" {
            x64_mov_rm(a,true,RAX,R15,SAVED_CTX);
            x64_add_ri(a,true,RAX,GL_STATE);
            host_return(a,0,true);
        }'''
        build.check_inline_context([frame])
        # Clearing the registry at restart is legal. Returning its address
        # through gl_runtime instead of gl_slot is not.
        build.check_inline_context(["x64_mov_mi32(a,true,R15,GL_REGISTRY,0);"])
        with self.assertRaisesRegex(SystemExit, "inline context"):
            build.check_inline_context([frame.replace("GL_STATE", "GL_REGISTRY")])
        for bad in ("884", "880 + 0", "GL_HTTPS_SCRATCH", "FILE_BUFFER"):
            for snippet in (frame.replace("GL_STATE", bad),
                            f"x64_mov_mi32(a,true,R15,{bad},0);"):
                with self.subTest(code=snippet), self.assertRaisesRegex(SystemExit, "inline context"):
                    build.check_inline_context([snippet])

    def test_bad_owner(self):
        for field in [("GL_X", 884, 4), ("GL_X", 876, 8), ("GL_X", 880, 8),
                      ("GL_X", 1000, 8), ("GL_X", 1016, 16), ("GL_X", 1024, 8),
                      ("GL_X", 832, 8), ("GL_X", 904, 8), ("GL_X", 888, 16),
                      ("GL_X", 840, 0), ("GL_STATE", 1016, 8)]:
            with self.subTest(field=field), self.assertRaises(SystemExit):
                build.private_constants((*build.PRIVATE_CONTEXT[:-1], field))
        with self.assertRaisesRegex(SystemExit, "unclaimed"):
            build.private_constants(build.PRIVATE_CONTEXT[:-1])

    def test_access_width_and_owner(self):
        for owner, code in [
            ("scheduler", "x64_mov_rm(a,true,RAX,R15,GL_WORKER_LEN+4);"),
            ("scheduler", "x64_mov_rm(a,false,RAX,R15,GL_FEATURES);"),
            ("fast", "x64_mov_rm(a,true,RAX,R15,GL_REGISTRY-1);"),
            ("https", "x64_mov_rm(a,true,RAX,R15,1000);"),
            ("https", "x64_mov_rm(a,true,RAX,R15,880);"),
            ("https", "x64_mov_rm(a,true,RAX,R15,FILE_BUFFER);"),
            ("https", "x64_mov_rm(a,true,RAX,R15,GL_REGISTRY);"),
            ("https", "x64_mov_mr(a,false,R15,GL_HTTPS_SCRATCH,RAX);"),
            ("https", "x64_mov_mr(a,true,R15,DIR_COUNT,RAX);"),
            ("https", "x64_mov_mr(a,true,R15,884,RAX);"),
            ("https", "x64_mov_mr(a,true,R15,880 + 0,RAX);"),
            ("https", "x64_mov_mr(a,true,R15,\n880,RAX);"),
            ("https", "x64_mov_rm(a,true,RAX,R15,OTHER);"),
            ("https", "x64_mov_rr(a,true,RAX,R15);"),
            ("other", "x64_mov_mr(a,true,R15,GL_STATE,RAX);"),
        ]:
            with self.subTest(code=code), self.assertRaisesRegex(SystemExit, "context access"):
                build.check_context_uses(owner, code)
        build.check_context_uses("scheduler", "x64_mov_rm(a,false,RAX,R15,GL_WORKER_LEN+4);")
        build.check_context_uses("https", "x64_mov_mr(a,true,R15,GL_HTTPS_SCRATCH,RAX); // 1000")
        build.check_context_uses("https", "x64_mov_rm(a,false,RAX,R15,GL_FEATURES);")
        build.check_context_uses("https", "x64_mov_mr(a,true,R15,880,RAX);", legacy_https=True)
        with self.assertRaisesRegex(SystemExit, "context access"):
            build.check_context_uses("https", "x64_mov_mr(a,true,R15,1000,RAX);", legacy_https=True)


class Installer(unittest.TestCase):
    def setUp(self):
        if not ROOTS:
            self.skipTest("run this script with wtime roots for installer checks")

    def copy_tree(self, root, tree):
        aot = tree / "src/aot"
        shutil.copytree(root / "src/aot", aot)
        script = root / "scripts/x64_context.py"
        if script.exists():
            (tree / "scripts").mkdir()
            shutil.copy(script, tree / "scripts")
        return aot

    def test_installer(self):
        for root in ROOTS:
            with self.subTest(root=root), tempfile.TemporaryDirectory() as tmp:
                tree = Path(tmp)
                aot = self.copy_tree(root, tree)
                build.install_runner_bindings(tree)
                host = (aot / "x64_host.goose").read_text()
                asm = (aot / "x64_asm.goose").read_text()
                proc = (aot / "x64_process.goose").read_text()
                if "CTX_ENV_LIMIT" in asm:
                    self.assertIn("CTX_ENV_LIMIT: i32 = 56;", asm)
                    self.assertIn("R10, CTX_ENV_LIMIT);", host)
                else:
                    self.assertIn("R10, 56);\n    x64_jcc(a, CC_AE, invalid);", host)
                for name, start, _ in build.PRIVATE_CONTEXT:
                    self.assertEqual(asm.count(f"const {name}: i32 = {start};"), 1)
                self.assertEqual(proc.count("R15,GL_WORKER_LEN+4);"), 3)
                self.assertIn("R15,GL_REGISTRY,0);", proc)
                self.assertIn("R15, GL_FEATURES, R10);", proc)
                self.assertIn("RAX,GL_STATE);", proc)
                self.assertIn("RAX,GL_REGISTRY);", proc)
                if "FILE_BUFFER" in proc:
                    self.assertIn("FILE_BUFFER: i32 = 1000;", host + asm)
                    self.assertIn("RDI,FILE_BUFFER-", proc)
                with self.assertRaisesRegex(SystemExit, "unreviewed"):
                    build.install_runner_bindings(tree)

    def test_inline_reject_before_write(self):
        original = build.check_inline_context

        def corrupt(snippets):
            self.assertTrue(any("R15,GL_STATE,0" in s for s in snippets))
            original([s.replace("R15,GL_STATE,0", "R15,884,0") for s in snippets])

        for root in ROOTS:
            with self.subTest(root=root), tempfile.TemporaryDirectory() as tmp:
                tree = Path(tmp)
                aot = self.copy_tree(root, tree)
                before = build.context_digest(aot)
                with patch.object(build, "check_inline_context", corrupt):
                    with self.assertRaisesRegex(SystemExit, "inline context"):
                        build.install_runner_bindings(tree)
                self.assertEqual(build.context_digest(aot), before)
                script = tree / "scripts/x64_context.py"
                if script.exists():
                    script.write_text("raise AssertionError('unreviewed generator executed')")
                    with self.assertRaisesRegex(SystemExit, "unreviewed wtime context generator"):
                        build.install_runner_bindings(tree)
                    self.assertEqual(build.context_digest(aot), before)

    def test_reject_before_write(self):
        changes = [
            ("x64_host", "x64_mov_mr(a,true,R15,884,RAX);"),
            ("x64_host", "x64_mov_mr(a,true,R15,880 + 0,RAX);"),
            ("x64_process", "let OTHER: i32 = 880 + 0;"),
            ("x64_codegen", "x64_mov_rm(a,true,RAX,R15,\n  0x370);"),
            ("x64_tables", "x64_mov_mr(a,true,R15,836,RAX);"),
            ("x64_vreg", "x64_mov_rm(a,false,RAX,R15,1014);"),
            ("x64_new", "x64_mov_mr(a,true,R15,ENV_KEYS + 61*8,RAX);"),
            ("support/new", "let OFFSET: i32 = 1008;"),
            ("x64_process", "x64_mov_rm(a,true,RAX,R15,SAVED_CTX); x64_add_ri(a,true,RAX,880);"),
        ]
        for root in ROOTS:
            with tempfile.TemporaryDirectory() as tmp:
                tree = Path(tmp)
                aot = tree / "src/aot"
                shutil.copytree(root / "src/aot", aot)
                for filename, code in changes:
                    with self.subTest(root=root, code=code):
                        path = aot / (filename + ".goose")
                        original = path.read_bytes() if path.exists() else None
                        path.write_bytes((original or b"") + b"\n" + code.encode() + b"\n")
                        before = build.context_digest(aot)
                        with self.assertRaisesRegex(SystemExit, "unreviewed wtime context"):
                            build.install_runner_bindings(tree)
                        self.assertEqual(build.context_digest(aot), before)
                        if original is None:
                            path.unlink()
                        else:
                            path.write_bytes(original)


if __name__ == "__main__":
    ROOTS = [Path(p) for p in sys.argv[1:]]
    if ROOTS:
        unittest.main(argv=sys.argv[:1], verbosity=2)
    else:
        build.OUT.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build.OUT) as tmp:
            build.unpack(Path(tmp))
            ROOTS = [Path(tmp) / f"wtime-{build.REV}"]
            unittest.main(argv=sys.argv[:1], verbosity=2)
