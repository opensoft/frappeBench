"""Check the real workspace generators and Compose paths without starting services."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SETUP = ("setup-frappe.sh", "setup_stack.sh")
CONFIG = ("docker-compose.yml", "docker-compose.override.yml",
          "devcontainer.json", "frappe-stack.json")


class WorkspacePaths(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        (self.home / "projects").mkdir()
        self.repo = self.home / "projects" / "fixture"
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"], USER="fixture")
        for folder in (".devcontainer", "devcontainer.example"):
            dest = self.repo / folder
            dest.mkdir(parents=True)
            for name in CONFIG:
                shutil.copyfile(ROOT / folder / name, dest / name)
        (self.repo / ".devcontainer/.env").touch()

    def render(self, workspace):
        config = workspace / ".devcontainer"
        # These JSONC templates use full-line comments.
        lines = (config / "devcontainer.json").read_text().splitlines()
        settings = json.loads("\n".join(s for s in lines if not s.lstrip().startswith("//")))
        self.assertEqual(settings["workspaceFolder"], "/workspace")
        result = subprocess.check_output([
            "docker", "compose", "--env-file", ".env", "--profile", "*",
            "-f", "docker-compose.yml", "-f", "docker-compose.override.yml",
            "config", "--no-env-resolution", "--format", "json",
        ], cwd=config, env=self.env, text=True, timeout=30)
        services = json.loads(result)["services"]
        volumes = {name: {v["target"]: v for v in service.get("volumes", [])}
                   for name, service in services.items()}
        app = volumes["frappe"]
        self.assertEqual(Path(app["/workspace"]["source"]), workspace)
        projects = app["/workspace/projects"]
        # Compose versions differ on which boolean is omitted in normalized JSON.
        # Check each explicit guard in the source and reject a rendered true override.
        declarations = (config / "docker-compose.yml").read_text().split("- type: bind")
        for target in ("/workspace/projects", "/repo/scripts", "/frappebench/.devcontainer"):
            if target in app:
                self.assertEqual(app[target]["type"], "bind")
                block, = [b for b in declarations if f"target: {target}\n" in b]
                self.assertIn("create_host_path: false", map(str.strip, block.splitlines()))
                self.assertFalse((app[target].get("bind") or {}).get("create_host_path"))
        self.assertFalse(projects.get("read_only", False))
        self.assertEqual(Path(projects["source"]), self.home / "projects")
        for name, mounts in volumes.items():
            if name != "frappe":
                for target in ("/workspace/projects", "/repo/scripts", "/frappebench/.devcontainer"):
                    self.assertNotIn(target, mounts)
        return app

    def test_root(self):
        volumes = self.render(self.repo)
        self.assertEqual(Path(volumes["/frappebench"]["source"]), self.repo)
        self.assertNotIn("/repo/scripts", volumes)

    def test_create_and_refresh(self):
        # Keep project detection, AI and rebuilds out of this offline fixture.
        scripts = self.repo / "scripts"
        lib = scripts / "lib"
        lib.mkdir(parents=True)
        (lib / "common.sh").write_text("""
log_info() { :; }
log_warn() { :; }
log_section() { :; }
log_subsection() { :; }
log_success() { :; }
display_project_context() { :; }
init_ai_assistant() { :; }
validate_workspace_operation() { :; }
report_success_to_ai() { :; }
detect_project_context() {
    GIT_ROOT=$PWD
    WORKSPACES_DIR=$GIT_ROOT/workspaces
    PROJECT_TYPE=fixture
}
""")
        for name in ("git-project.sh", "ai-assistant.sh", "ai-provider.sh"):
            (lib / name).touch()
        for name in SETUP:
            shutil.copyfile(ROOT / "scripts" / name, scripts / name)

        workspace = self.repo / "workspaces" / "alpha"
        for action in ("new", "update"):
            with self.subTest(action=action):
                if action == "update":
                    # Prove refresh reinstates missing links and replaces stale Compose data.
                    for name in SETUP:
                        (workspace / "scripts" / name).unlink()
                    (workspace / ".devcontainer/docker-compose.yml").write_text("services: {}\n")
                generator = f"{action}-frappe-workspace.sh"
                shutil.copyfile(ROOT / "scripts" / generator, scripts / generator)
                subprocess.run(["bash", str(scripts / generator), "--skip-rebuild", "alpha"],
                               cwd=self.repo, env=self.env, check=True, stdout=subprocess.DEVNULL,
                               timeout=20)
                volumes = self.render(workspace)
                config = volumes["/frappebench/.devcontainer"]
                self.assertTrue(config["read_only"])
                self.assertEqual(Path(config["source"]), workspace / ".devcontainer")
                for name in ("frappe-stack.json", ".env"):
                    self.assertTrue((Path(config["source"]) / name).is_file())
                settings = (workspace / ".devcontainer/.env").read_text().splitlines()
                self.assertIn("PROJECT_NAME=fixture", settings)
                self.assertIn("COMPOSE_PROJECT_NAME=frappe-alpha", settings)
                self.assertIn("WORKSPACE_NAME=alpha", settings)
                self.assertIn("FRAPPE_BENCH_PATH=/workspace/bench", settings)
                mount = volumes["/repo/scripts"]
                self.assertTrue(mount["read_only"])
                for name in SETUP:
                    target = (workspace / "scripts" / name).readlink()
                    self.assertEqual(target, Path("/repo/scripts") / name)
                    self.assertTrue((Path(mount["source"]) / target.name).samefile(scripts / name))


if __name__ == "__main__":
    unittest.main()
