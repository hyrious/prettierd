"""Run with python3 test/formatters.py and both formatters installed globally."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

settings = {"format_on_save": "explicit", "save_on_format": True}
sys.modules["sublime"] = SimpleNamespace(
    platform=lambda: "windows" if sys.platform == "win32" else sys.platform,
    View=object, Region=lambda a, b: (a, b), load_settings=lambda _: settings, decode_value=json.loads,
    set_timeout_async=lambda fn: fn(), status_message=print,
)
sys.modules["sublime_plugin"] = SimpleNamespace(
    TextCommand=object, ApplicationCommand=object, EventListener=object,
)
root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("plugin", root / "prettierd.py", submodule_search_locations=[str(root)])
plugin = importlib.util.module_from_spec(spec)
sys.modules["plugin"] = plugin
spec.loader.exec_module(plugin)


def check(folder):
    view = Mock()
    view.file_name.return_value = str(folder / "app.ts")
    project = {}
    project_settings = Mock(get=project.get, set=project.__setitem__)
    view.settings.return_value = project_settings
    view.change_count.return_value = 1
    view.substr.return_value = "let a=1,b=2;"
    view.size.return_value = len(view.substr.return_value)
    command = plugin.PrettierFormat()
    command.view = view
    listener = plugin.PrettierListener()

    listener.on_pre_save(view)
    view.run_command.assert_not_called()
    command.run(None, force=True)
    expected = view.run_command.call_args[0][1]["formatted"]
    assert expected.endswith(";\n")

    # The large-file fallback must format pending edits, not the saved file.
    settings["max_size"] = 1
    path = folder / "app.ts"
    path.write_text("let saved=0;")
    view.sel.return_value = []
    view.run_command.reset_mock()
    command.run(None, force=True)
    pending = view.run_command.call_args[0][1]
    assert pending["formatted"] == expected, pending
    assert pending["revision"] == view.change_count.return_value
    assert path.read_text() == "let saved=0;"

    # An edit after the CLI started must invalidate its result.
    view.change_count.return_value = 2
    command.run(None, **pending)
    view.insert.assert_not_called()
    view.erase.assert_not_called()
    view.change_count.return_value = 1

    # Warnings can precede the cursor offset on stderr.
    config = folder / ".prettierrc"
    config.write_text('{"unknownOption": true}')
    for enabled in (False, True):
        settings["cursor"] = enabled
        view.sel.return_value = [SimpleNamespace(a=0, b=7)]
        view.run_command.reset_mock()
        command.run(None, force=True)
        result = view.run_command.call_args[0][1]
        assert result["formatted"] == expected, result
        assert result["cursor"] == (expected.index(",") if enabled else None), result
    config.unlink()
    path.unlink()
    del settings["cursor"], settings["max_size"]

    project["@hyrious/format"] = True
    listener.on_pre_save(view)
    view.run_command.assert_called_with("prettier_format", {"save_on_format": True})
    for ext in "js jsx ts tsx cjs mjs cts mts".split():
        view.file_name.return_value = str(folder / ("app." + ext))
        view.run_command.reset_mock()
        command.run(None, force=True)
        view.set_status.assert_called_with("prettier", "@hyrious/format")
        result = view.run_command.call_args[0][1]
        assert result["formatted"] == "let a = 1, b = 2\n", result

    project["@hyrious/format"] = False
    settings["status_level"] = "verbose"
    plugin.sublime.status_message = Mock()
    command.run(None, **result)
    plugin.sublime.status_message.assert_called_once_with("@hyrious/format: formatted.")

    view.change_count.return_value = 2
    command.replace = Mock()
    command.run(None, **result)
    command.replace.assert_not_called()

    settings["@hyrious/format"] = True
    assert plugin.formatter_for(view, "app.ts") is plugin.PRETTIER
    del project["@hyrious/format"]
    assert plugin.formatter_for(view, "app.ts") is plugin.HYRIOUS_FORMAT
    view.file_name.return_value = str(folder / "app.json")
    view.substr.return_value = '{"x":1}'
    command.run(None, force=True)
    assert view.run_command.call_args[0][1]["formatted"] == '{ "x": 1 }\n'
    view.file_name.return_value = str(folder / "app.ts")
    view.substr.return_value = "let a=1,b=2;"
    (folder / ".editorconfig").write_text("root = true\n[*.ts]\nindent_size = 4\n")
    view.substr.return_value = "if(x){\nrun()\n}"
    for ignore in [".hfmtignore", ".gitignore"]:
        rules = folder / ignore
        rules.write_text("app.ts\n")
        view.run_command.reset_mock()
        command.run(None)
        view.run_command.assert_not_called()
        view.set_status.assert_called_with("prettier", "@hyrious/format (ignored)")
        command.run(None, force=True)
        assert "\n    run()" in view.run_command.call_args[0][1]["formatted"]
        rules.unlink()
    (folder / ".editorconfig").write_text("root = true\n[*.ts]\nindent_size = 3\n")
    command.run(None)
    assert "\n   run()" in view.run_command.call_args[0][1]["formatted"]
    view.substr.return_value = "let a=1,b=2;"
    settings["file_exclude_patterns"] = ["app.*"]
    view.run_command.reset_mock()
    command.run(None)
    view.run_command.assert_not_called()
    settings["max_size"] = -1
    view.size.return_value = 20000
    command.run(None, force=True)
    assert view.run_command.call_args[0][1]["formatted"] == result["formatted"]


def check_local_plugins(folder):
    settings.clear()
    settings.update({"format_on_save": "explicit", "save_on_format": True})
    view = Mock()
    project = {}
    view.settings.return_value = Mock(get=project.get, set=project.__setitem__)
    view.change_count.return_value = 1
    view.sel.return_value = []
    command = plugin.PrettierFormat()
    command.view = view
    listener = plugin.PrettierListener()

    # 1. Local CJS and ESM-only Prettier plugins configured in .prettierrc
    proj = folder / "plugin-project"
    cjs_plugin = proj / "node_modules" / "prettier-plugin-dummy"
    cjs_plugin.mkdir(parents=True)
    (cjs_plugin / "package.json").write_text('{"name":"prettier-plugin-dummy","main":"index.js"}')
    (cjs_plugin / "index.js").write_text(
        'module.exports = {'
        'languages: [{ name: "Dummy", parsers: ["dummy"], extensions: [".dummy"] }],'
        'parsers: { dummy: { parse: t => ({ t }), astFormat: "dummy-ast", locStart: () => 0, locEnd: n => n.t.length } },'
        'printers: { "dummy-ast": { print: p => "DUMMY:" + p.getValue().t.trim() + "\\n" } }'
        '};'
    )

    esm_plugin = proj / "node_modules" / "prettier-plugin-esm"
    esm_plugin.mkdir(parents=True)
    (esm_plugin / "package.json").write_text(
        '{"name":"prettier-plugin-esm","type":"module","exports":{".":{"import":"./index.mjs"}}}'
    )
    (esm_plugin / "index.mjs").write_text(
        'export default {'
        'languages: [{ name: "Esm", parsers: ["esm"], extensions: [".esm"] }],'
        'parsers: { esm: { parse: t => ({ t }), astFormat: "esm-ast", locStart: () => 0, locEnd: n => n.t.length } },'
        'printers: { "esm-ast": { print: p => "ESM:" + p.getValue().t.trim() + "\\n" } }'
        '};'
    )

    (proj / ".prettierrc").write_text('{"plugins":["prettier-plugin-dummy","prettier-plugin-esm"]}')
    src = proj / "src"
    src.mkdir()

    for ext, parser_name, prefix in [(".dummy", "dummy", "DUMMY:"), (".esm", "esm", "ESM:")]:
        project.clear()
        view.file_name.return_value = str(src / ("file" + ext))
        view.substr.return_value = "hello"
        view.size.return_value = 5
        view.run_command.reset_mock()
        listener.on_pre_save(view)
        view.run_command.assert_called_with("prettier_format", {"save_on_format": True})
        view.run_command.reset_mock()
        command.run(None)
        view.set_status.assert_called_with("prettier", f"Prettier ({parser_name})")
        assert view.run_command.call_args[0][1]["formatted"] == prefix + "hello\n"

    # 2. Local prettier package in node_modules/prettier + clearConfigCache + local CLI fallback
    local_proj = folder / "local-prettier"
    local_prettier = local_proj / "node_modules" / "prettier"
    local_prettier.mkdir(parents=True)
    (local_prettier / "package.json").write_text('{"name":"prettier","version":"3.0.0","main":"index.js"}')
    (local_prettier / "index.js").write_text(
        'let cleared = false;'
        'module.exports = {'
        'version: "3.0.0",'
        'resolveConfig: async () => ({}),'
        'resolveConfigFile: async () => null,'
        'clearConfigCache: async () => { cleared = true; },'
        'getFileInfo: async () => ({ ignored: false, inferredParser: "local-parser" }),'
        'formatWithCursor: async (text) => ({ formatted: (cleared ? "CLEARED:" : "LOCAL:") + text, cursorOffset: -1 })'
        '};'
    )
    local_src = local_proj / "src"
    local_src.mkdir()
    local_file = local_src / "app.js"
    project.clear()
    view.file_name.return_value = str(local_file)
    view.substr.return_value = "abc"
    view.size.return_value = 3
    view.run_command.reset_mock()
    command.run(None, force=True)
    view.set_status.assert_called_with("prettier", "Prettier (local-parser)")
    assert view.run_command.call_args[0][1]["formatted"] == "LOCAL:abc"

    assert json.loads(plugin.call("clearConfigCache"))["ok"] is None
    view.run_command.reset_mock()
    command.run(None, force=True)
    assert view.run_command.call_args[0][1]["formatted"] == "CLEARED:abc"

    # Large-file CLI fallback should prefer local node_modules/.bin/prettier and project cwd
    bin_dir = local_proj / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    is_windows = sys.platform == "win32"
    cli_bin = bin_dir / ("prettier.cmd" if is_windows else "prettier")
    cli_script = local_proj / "mock-cli.py"
    cli_script.write_text(
        "import os, sys\n"
        "sys.stdout.write('CLI:' + os.path.basename(os.getcwd()) + ':' + sys.stdin.read())\n"
    )
    if is_windows:
        cli_bin.write_text(f'@"{sys.executable}" "{cli_script}" %*\r\n')
    else:
        cli_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{cli_script}" "$@"\n')
        cli_bin.chmod(0o755)
    settings["max_size"] = 1
    view.run_command.reset_mock()
    command.run(None, force=True)
    assert view.run_command.call_args[0][1]["formatted"] == "CLI:src:abc"

    # Prettier 3 local package: prefer ESM index.mjs over index.cjs.
    settings.pop("max_size", None)
    v3_proj = folder / "local-prettier-v3"
    v3_prettier = v3_proj / "node_modules" / "prettier"
    v3_prettier.mkdir(parents=True)
    (v3_prettier / "package.json").write_text('{"name":"prettier","version":"3.1.0"}')
    (v3_prettier / "index.mjs").write_text(
        'export default {'
        'version: "3.1.0",'
        'resolveConfig: async () => ({}),'
        'clearConfigCache: async () => {},'
        'getFileInfo: async () => ({ ignored: false, inferredParser: "esm-parser" }),'
        'formatWithCursor: async (text) => ({ formatted: "ESM:" + text, cursorOffset: -1 })'
        '};'
    )
    (v3_prettier / "index.cjs").write_text('module.exports = { version: "3.1.0" }')
    v3_src = v3_proj / "src"
    v3_src.mkdir()
    v3_file = v3_src / "app.js"
    project.clear()
    view.file_name.return_value = str(v3_file)
    view.substr.return_value = "abc"
    view.size.return_value = 3
    view.run_command.reset_mock()
    command.run(None, force=True)
    view.set_status.assert_called_with("prettier", "Prettier (esm-parser)")
    assert view.run_command.call_args[0][1]["formatted"] == "ESM:abc"


with socket.socket() as sock, socket.socket() as other:
    sock.bind(("127.0.0.1", 0))
    plugin.server = sock.getsockname()
    # An inherited PORT must not override the port passed by the plugin.
    other.bind(("127.0.0.1", 0))
    env = dict(os.environ, PORT=str(other.getsockname()[1]))
with tempfile.TemporaryDirectory() as folder:
    proc = subprocess.Popen(["node", plugin.script, str(plugin.server[1]), str(os.getpid())],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert json.loads(proc.stdout.readline())["ok"] == plugin.server[1]
        plugin.ready = True
        check(Path(folder))
        check_local_plugins(Path(folder))
        plugin.quit_away()
        assert proc.wait(timeout=5) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
