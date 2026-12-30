#
# Protocol see ./prettier.mjs
#
import sublime, sublime_plugin
import os, pathlib, socket, json, subprocess, threading, fnmatch
from typing import NamedTuple
from .lib.diff_match_patch import diff_match_patch
from .lib.utils import tcp_request, make_request, get_file_extension_from_view, get_parser_from_ext

__version__ = "0.2.0"

script = pathlib.Path(__file__).parent.joinpath('prettierd.mjs').resolve()

save_without_format = False

server = ('localhost', 9870)
seq = 0
ready = False
respawning = False


def load_settings():
    return sublime.load_settings('prettier.sublime-settings')


def call(*args, **kwargs):
    global seq
    seq += 1
    return tcp_request(server, make_request(*args, seq=seq, **kwargs))


def plugin_loaded():
    global server
    settings = load_settings()
    port = settings.get('port') or 9870
    if port != 9870: server = ('localhost', port)
    # try get existing server
    sublime.set_timeout_async(knock_knock)


def plugin_unloaded():
    sublime.set_timeout_async(clear_status)


def clear_status():
    for window in sublime.windows():
        for view in window.views():
            view.erase_status("prettier")
            view.settings().erase("prettierd_file_info")


def quit_away():
    try:
        call("quit")
    except:
        pass


def knock_knock():
    global ready
    try:
        data = call("ping")
        response = sublime.decode_value(data)
        if "ok" in response:
            print("prettierd: use existing server")
            status_verbose("Prettier: ready.")
            ready = True
            sublime.set_timeout_async(refresh_views)
            return
    except:
        pass
    # no existing server, spawn one
    quit_away()
    spawn_subprocess()


def spawn_subprocess():
    global ready
    print("prettierd: spawning subprocess")
    status_verbose("Prettier: warming up...")
    si = None
    if sublime.platform() == "windows":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    proc = subprocess.Popen(
        ["node", script, str(server[1]), str(os.getpid())],
        startupinfo=si,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    io = proc.stdout
    res = io.readline()
    if "EADDRINUSE" in res:
        print("prettierd: conflict with existing server?")
        quit_away()
        return sublime.set_timeout_async(spawn_subprocess, 3000)
    print("prettierd:", res, end='')
    if "ok" in sublime.decode_value(res):
        print("prettierd: spawn success")
        status_verbose("Prettier: ready.")
        ready = True
        sublime.set_timeout_async(refresh_views)
        return


def regenerate():
    global respawning, ready
    if respawning: return
    print("prettierd: server down, respawning...")
    respawning = True
    ready = False
    quit_away()
    spawn_subprocess()
    respawning = False


def refresh_views():
    for window in sublime.windows():
        for view in window.views():
            check_formattable(view)


class Formatter(NamedTuple):
    name: str
    method: str
    error_hint: str = ""


PRETTIER = Formatter("Prettier", "format", "open console to see error message.")
HFMT = Formatter("@hyrious/format", "formatHfmt")


def formatter_for(view, filename):
    enabled = view.settings().get("@hyrious/format", load_settings().get("@hyrious/format", False))
    if enabled and filename.lower().endswith((".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")):
        return HFMT
    return PRETTIER


def check_formattable(view):
    filename = view.file_name()
    if not filename:
        ext = get_file_extension_from_view(view)
        if not ext: return
        filename = "main" + ext
    formatter = formatter_for(view, filename)
    parser = None
    if is_ignored(filename):
        parser = "ignored"
    elif formatter is PRETTIER:
        parser = is_overridden(filename) or prettier_parser(view, filename)
        if not parser: return
    label = f"{formatter.name} ({parser})" if parser else formatter.name
    view.set_status("prettier", label)
    return filename, formatter, parser


def prettier_parser(view, filename):
    cached = view.settings().get("prettierd_file_info")
    if cached and cached["path"] == filename:
        return cached["parser"]
    try:
        response = sublime.decode_value(call("getFileInfo", {"path": filename}))
    except:
        return sublime.set_timeout_async(regenerate)
    if "err" in response:
        return status_error(response["err"])
    info = response["ok"]
    parser = "ignored" if info.get("ignored") else info.get("inferredParser") or "off"
    view.settings().set("prettierd_file_info", {"path": filename, "parser": parser})
    return parser


def is_ignored(filename):
    settings = load_settings()
    filename = os.path.basename(filename)
    for p in settings.get('file_exclude_patterns') or []:
        if fnmatch.fnmatch(filename, p): return True


def is_overridden(filename):
    settings = load_settings()
    filename = os.path.basename(filename)
    overrides = settings.get("overrides", {})
    for p in overrides:
        if fnmatch.fnmatch(filename, p): return overrides[p]
    return None


def is_status_verbose():
    settings = load_settings()
    return settings.get('status_level') == 'verbose'


def status_verbose(message):
    if is_status_verbose():
        sublime.status_message(message)


def status_error(message):
    sublime.status_message(message)


class PrettierFormat(sublime_plugin.TextCommand):
    def run(self, edit, save_on_format=False, force=False, formatted=None, cursor=None, revision=None, name="Prettier"):
        if not ready: return
        if formatted is not None:
            if revision is not None and revision != self.view.change_count(): return
            self.replace(edit, formatted, name, cursor=cursor, save_on_format=save_on_format)
        else:
            self.format(save_on_format=save_on_format, force=force)

    def replace(self, edit, formatted, name, cursor=None, save_on_format=False):
        original = self.view.substr(sublime.Region(0, self.view.size()))
        patches = diff_match_patch().patch_make(original, formatted)
        for obj in patches:
            point = obj.start1
            for i, text in obj.diffs:
                if i == 0:
                    point += len(text)
                elif i == 1:
                    self.view.insert(edit, point, text)
                    point += len(text)
                elif i == -1:
                    self.view.erase(edit, sublime.Region(point, point + len(text)))
        if cursor and cursor > 0:
            sel = self.view.sel()
            sel.clear()
            sel.add(sublime.Region(cursor, cursor))
        if save_on_format:
            sublime.set_timeout(lambda: self.view.run_command("save", { 'quiet': True, 'async': True }), 100)
            sublime.set_timeout_async(lambda: status_verbose(f'{name}: formatted.'), 110)
        else:
            status_verbose(f'{name}: formatted.')

    def format(self, save_on_format=False, force=False):
        sublime.set_timeout_async(lambda: self._format(save_on_format=save_on_format, force=force))

    def _format(self, save_on_format=False, force=False):
        settings = load_settings()
        info = check_formattable(self.view)
        if not info: return
        path, formatter, parser = info
        if not force and parser in ("off", "ignored"): return
        params = {"path": path, "force": force}
        if formatter is PRETTIER:
            if parser != "svelte" and settings.get("cursor", False) and self.view.sel():
                params["cursor"] = self.view.sel()[0].b
            if self._too_large():
                return self._format_manually(path, save_on_format=save_on_format, cursor=params.get("cursor"))
            if parser in ("off", "ignored"):
                parser = get_parser_from_ext(os.path.splitext(path)[1])
                if not parser: return
            params["parser"] = parser
        revision = self.view.change_count()
        params["contents"] = self.view.substr(sublime.Region(0, self.view.size()))
        try:
            data = call(formatter.method, params)
        except:
            return sublime.set_timeout_async(regenerate)
        response = sublime.decode_value(data)
        if response.get("ok", {}).get("ignored"):
            self.view.set_status("prettier", f"{formatter.name} (ignored)")
        elif "ok" in response and "formatted" in response["ok"]:
            if response["ok"]["formatted"] == params["contents"]:
                status_verbose(f'{formatter.name}: unchanged.')
            else:
                self.view.run_command("prettier_format", {
                    "formatted": response["ok"]["formatted"],
                    "cursor": response["ok"].get("cursorOffset"),
                    "revision": revision,
                    "name": formatter.name,
                    "save_on_format": save_on_format
                })
        elif "err" in response:
            print(response["err"])
            status_error(f'{formatter.name}: {formatter.error_hint or response["err"]}')

    def _format_manually(self, path: str, save_on_format=False, cursor=None):
        si = None
        is_windows = sublime.platform() == "windows"
        cmd = "prettier.cmd" if is_windows else "prettier"
        cwd = None
        if os.path.isabs(path):
            folder = os.path.dirname(path)
            while True:
                if cwd is None and os.path.isdir(folder):
                    cwd = folder
                local = os.path.join(folder, "node_modules", ".bin", cmd)
                if os.path.isfile(local):
                    cmd = local
                    break
                parent = os.path.dirname(folder)
                if parent == folder:
                    break
                folder = parent
        revision = self.view.change_count()
        contents = self.view.substr(sublime.Region(0, self.view.size()))
        if is_windows:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        try:
            args = [cmd, "--stdin-filepath", path]
            if cursor is not None:
                args.append('--cursor-offset')
                args.append(str(cursor))
            proc = subprocess.Popen(
                args,
                startupinfo=si,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding='utf-8',
            )
            stdout, stderr = proc.communicate(input=contents, timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            status_error("Prettier: timeout.")
            return
        if proc.returncode != 0:
            print(stderr)
            status_error("Prettier: open console to see error message.")
            return
        # Prettier writes warnings and the optional cursor offset to stderr.
        messages = stderr.splitlines()
        offset = None
        if cursor is not None and messages and messages[-1].isdigit():
            offset = int(messages.pop())
        if messages:
            print("\n".join(messages))
        if stdout == contents:
            status_verbose('Prettier: unchanged.')
        else:
            self.view.run_command("prettier_format", {
                "formatted": stdout,
                "cursor": offset,
                "revision": revision,
                "save_on_format": save_on_format
            })

    def _too_large(self):
        settings = load_settings()
        max_size = settings.get('max_size') or 10240
        if max_size < 0: max_size = 10240
        return self.view.size() >= max_size


class PrettierSaveWithoutFormat(sublime_plugin.TextCommand):
    def run(self, edit):
        global save_without_format
        save_without_format = True
        sublime.set_timeout_async(self._restore, 500)
        sublime.set_timeout(lambda: self.view.run_command("save", { 'quiet': True, 'async': True }), 100)

    def _restore(self):
        global save_without_format
        save_without_format = False


class PrettierClearCache(sublime_plugin.ApplicationCommand):
    def run(self):
        if not ready: return
        call("clearConfigCache")
        clear_status()
        status_error('Prettier: cleared cache.')


class PrettierRestart(sublime_plugin.ApplicationCommand):
    def run(self):
        if not ready: return
        sublime.set_timeout_async(regenerate)
        status_error('Prettier: restarting...')


class PrettierListener(sublime_plugin.EventListener):
    def on_exit(self):
        quit_away()

    def on_pre_save(self, view):
        settings = load_settings()
        if not ready or save_without_format: return
        format_on_save = settings.get('format_on_save')
        if not format_on_save: return
        if format_on_save == "explicit":
            filename = view.file_name()
            if not filename: return
            if formatter_for(view, filename) is PRETTIER and not self._has_prettierrc(filename):
                return
        save_on_format = settings.get('save_on_format')
        max_size = settings.get('max_size') or 10240
        if max_size < 0 or view.size() < max_size:
            view.run_command('prettier_format', { 'save_on_format': save_on_format })

    def on_post_save(self, view):
        if not ready: return
        filename = view.file_name()
        if not filename: return
        filename = os.path.basename(filename)
        if filename == 'package.json' or 'prettierrc' in filename:
            call("clearConfigCache")

    def on_activated(self, view):
        if not ready: return
        sublime.set_timeout_async(lambda: check_formattable(view))

    def _has_prettierrc(self, p):
        if not p: return False
        while True:
            folder = os.path.dirname(p)
            if folder == p or not os.path.isdir(folder): return False
            names = os.listdir(folder)
            for name in names:
                if 'prettierrc' in name:
                    return True
            if 'package.json' in names:
                return False
            p = folder
        return False
