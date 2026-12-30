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
    assert plugin.formatter_for(view, "app.ts") is plugin.HFMT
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


with socket.socket() as sock, socket.socket() as other:
    sock.bind(("127.0.0.1", 0))
    plugin.server = sock.getsockname()
    # An inherited PORT must not override the port passed by the plugin.
    other.bind(("127.0.0.1", 0))
    env = dict(os.environ, PORT=str(other.getsockname()[1]))
with tempfile.TemporaryDirectory() as folder:
    proc = subprocess.Popen(["node", plugin.script, str(plugin.server[1]), str(os.getpid())],
                            stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert json.loads(proc.stdout.readline())["ok"] == plugin.server[1]
        plugin.ready = True
        check(Path(folder))
        plugin.quit_away()
        assert proc.wait(timeout=5) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
