//
// Protocol
//
// All messages are represented in JSON. I know JSON is not fast,
// but it should just be ok.
//
// So, the prettierd.py controls a subprocess which spawns "node {this_file}".
//
// We identify the start is success with an one-line log: {"ok":9870},
// which means we are listening on port 9870.
// Any other text it read means it failed.
//
// Then, we start a simple TCP server to perform request-response based
// communication. A request is ended with its write stream being shutdown.
//
// Not using stdin-stdout is for multiple request can be handled asynchronously.
//
// [Seq-Graph]
// py: knock knock, is you alive? (tcp.send(9870, { method: "ping" }))
// js: pong             // wow, use it
//     ...              // error or timeout!
//
// py: spawn js, read one line from stdout (in a thread)
// js: load the formatters, start the server, log {"ok":9870}
//
// py: ok I know you are alive, tell me if "a.mjs" is formattable?
// js: {"ok":"babel"}   // returns the parser, can be null if not formattable.
//     {"err":"reason"} // something went wrong.
//     ...              // timeout!
// if ok, the py part marks the file as formattable or not.
// if err, the py part prints the error message and do nothing.
// if timeout, assume the node process die. Try re-spawn.
//
// py: ok please format this file "a.mjs", and the parser is "babel".
// js: {"ok":"a = 1;\n"} // returns the formatted result.
//     {"err":"reason"}  // something went wrong.
//     ...               // timeout!
//
// Unfortunately, python subprocessing is a bit buggy, given:
// 1. Sublime Text is always using the same plugin process to run python code.
// 2. Python is always creating a *detached* subprocess.
// 3. Python cannot send SIGINT correctly, it can only terminate directly.
//    To prevent zombie process, we have to send { method: "quit" }.
import { existsSync, readFileSync } from 'fs'
import { spawnSync } from 'child_process'
import { join, dirname, isAbsolute, resolve } from 'path'
import { pathToFileURL } from 'url'
import { createServer } from 'net'
import { createRequire } from 'module'

const exit = process.exit

process.stdin.on('data', e => {
  if (e.toString().startsWith('q')) exit(2);
})

const win = process.platform === 'win32'
// npm root -g is slow, try the usual places first.
const defaultRoot = win
  ? join(process.env.APPDATA, 'npm', 'node_modules')
  : process.platform === 'darwin'
    ? '/opt/homebrew/lib/node_modules'
    : '/usr/local/lib/node_modules'

let npmRoot

function get_npm_root() {
  if (npmRoot === undefined) {
    const npm = win ? 'npm.cmd' : 'npm'
    npmRoot = spawnSync(npm, ['root', '-g'], { shell: win, encoding: 'utf8' }).stdout?.trim() || ''
  }
  return npmRoot
}

async function import_global(name) {
  let root = defaultRoot
  if (!existsSync(join(root, name))) {
    root = get_npm_root()
  }
  if (!root || !existsSync(join(root, name))) {
    throw new Error('Missing ' + name + '. Run npm i -g ' + name)
  }
  // loader.cjs doesn't have to exist. We just need a place to resolve packages from.
  const require = createRequire(join(root, 'loader.cjs'))
  return import(pathToFileURL(require.resolve(name)))
}

function find_up(dir, fn) {
  let prev = null
  while (prev !== dir) {
    const found = fn(dir)
    if (found) return found;
    prev = dir
    dir = dirname(dir)
  }
  return null
}

const entryFiles = ['index.mjs', 'index.cjs', 'index.js']

function find_local_prettier(filePath) {
  return find_up(dirname(filePath), dir => {
    for (const name of entryFiles) {
      const entry = join(dir, 'node_modules', 'prettier', name)
      if (existsSync(entry)) return entry;
    }
  })
}

function find_node_modules_parent(filePath) {
  return find_up(dirname(filePath), dir => existsSync(join(dir, 'node_modules')) && dir)
}

function read_package_entry(pkgDir) {
  let pkg
  try {
    pkg = JSON.parse(readFileSync(join(pkgDir, 'package.json'), 'utf8'))
  } catch {
    return null
  }
  let entry = pkg.exports
  if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
    entry = '.' in entry ? entry['.'] : entry
  }
  if (entry && typeof entry === 'object') {
    entry = entry.import ?? entry.default ?? entry.node
  }
  if (typeof entry !== 'string') entry = pkg.module || pkg.main;
  for (const file of [entry, ...entryFiles]) {
    if (typeof file !== 'string') continue;
    const resolved = resolve(pkgDir, file)
    if (existsSync(resolved)) return resolved;
  }
  return null
}

function resolve_package(specifier, baseDir) {
  try {
    return createRequire(join(baseDir, 'noop.js')).resolve(specifier)
  } catch (err) {
    if (err?.code !== 'ERR_PACKAGE_PATH_NOT_EXPORTED') return null;
  }
  const parts = specifier.split('/')
  const name = specifier.startsWith('@') ? parts.slice(0, 2).join('/') : parts[0]
  if (name !== specifier) return null;
  const pkgDir = find_up(baseDir, dir => {
    const p = join(dir, 'node_modules', name)
    return existsSync(join(p, 'package.json')) && p
  })
  return pkgDir ? read_package_entry(pkgDir) : null
}

function global_roots() {
  const roots = []
  if (existsSync(defaultRoot)) roots.push(defaultRoot);
  if (npmRoot && npmRoot !== defaultRoot) roots.push(npmRoot);
  return roots
}

const pluginCache = new Map()

function resolve_plugin(plugin, filePath) {
  if (typeof plugin !== 'string' || isAbsolute(plugin) || plugin.startsWith('file://')) {
    return plugin
  }
  const baseDir = filePath && isAbsolute(filePath) ? dirname(filePath) : null
  const cacheKey = (baseDir || '') + '\0' + plugin
  if (pluginCache.has(cacheKey)) return pluginCache.get(cacheKey);
  let resolved = baseDir ? resolve_package(plugin, baseDir) : null
  if (!resolved) {
    for (const root of global_roots()) {
      resolved = resolve_package(plugin, dirname(root))
      if (resolved) break;
    }
  }
  const result = resolved || plugin
  pluginCache.set(cacheKey, result)
  return result
}

function resolve_plugins(plugins, filePath) {
  return plugins.map(plugin => resolve_plugin(plugin, filePath))
}

function find_ignore_path(p) {
  const ignorePath = []
  let dir = dirname(p)
  let prev = null
  let tmp = ''
  while (prev !== dir) {
    if (existsSync((tmp = join(dir, '.prettierignore')))) ignorePath.push(tmp);
    if (existsSync((tmp = join(dir, '.gitignore')))) ignorePath.push(tmp);
    if (existsSync(join(dir, 'package.json'))) break;
    if (ignorePath.length) break;
    prev = dir
    dir = dirname(dir)
  }
  return ignorePath
}

function create_server(port, handler) {
  let server = createServer({ allowHalfOpen: true }, handler)
  server.on('error', err => console.error(err.message))
  server.listen(port, () => console.log('{"ok":%d}', port))
  return server
}

function get_port() {
  return Number.parseInt(process.argv[2]) || Number(process.env.PORT) || 9870
}

function get_ppid() {
  return Number.parseInt(process.argv[3]) || Number(process.env.PPID) || 0
}

function is_running(pid) {
  try {
    return process.kill(pid, 0)
  } catch (error) {
    return error.code === 'EPERM'
  }
}

// let [ok, err] = await go(do_some_async_work_which_may_throw_error)
// if (err) console.log(...)
async function go(promise) {
  try {
    return [await promise]
  } catch (error) {
    return [, error]
  }
}

// @hyrious/format is optional. Keep the error in case someone asks for it later.
let hyrious_format

async function get_hyrious_format() {
  const [mod, err] = await (hyrious_format ??= go(import_global('@hyrious/format')))
  if (err) throw err;
  return mod
}

const { default: globalPrettier } = await import_global('prettier').catch(err => {
  console.log(JSON.stringify({ err: String(err) }))
  exit(1)
})

const prettierCache = new Map()
const prettierPathCache = new Map()

function find_cached_prettier(filePath) {
  const dir = dirname(filePath)
  if (prettierPathCache.has(dir)) return prettierPathCache.get(dir);
  const resolved = find_local_prettier(filePath)
  prettierPathCache.set(dir, resolved)
  return resolved
}

async function get_prettier(filePath) {
  if (!filePath || !isAbsolute(filePath)) return globalPrettier;
  const resolved = find_cached_prettier(filePath)
  if (!resolved) return globalPrettier;
  let promise = prettierCache.get(resolved)
  if (!promise) {
    promise = import(pathToFileURL(resolved).href).then(mod => mod.default ?? mod)
    prettierCache.set(resolved, promise)
  }
  try {
    return await promise
  } catch {
    prettierCache.delete(resolved)
    return globalPrettier
  }
}

async function resolve_options(prettier, path, resolveConfigOpts) {
  const config = await prettier.resolveConfig(path, resolveConfigOpts)
  const options = { ...config }
  if (config?.plugins?.length) {
    options.plugins = resolve_plugins(config.plugins, path)
  }
  if (prettier.version?.startsWith('2.') && options.pluginSearchDirs === undefined && isAbsolute(path)) {
    const nmParent = find_node_modules_parent(path)
    if (nmParent) options.pluginSearchDirs = [nmParent];
  }
  return options
}

const PORT = Symbol('port')
const HANDLE = Symbol('handle')
const ON_QUIT = Symbol('onQuit')

class Prettied {
  constructor(on_quit) {
    this[PORT] = get_port()
    this[ON_QUIT] = on_quit
  }
  [HANDLE](con) {
    let chunks = []
    con.on('data', chunk => chunks.push(chunk))
    con.on('end', async () => {
      let raw = Buffer.concat(chunks).toString()
      const { id, method, params } = JSON.parse(raw)
      if (method === 'quit') {
        this[ON_QUIT](con, id)
      } else if (method in this) {
        const [ok, err] = await go(this[method](params))
        if (err) {
          con.end(JSON.stringify({ id, err: String(err) }))
        } else {
          con.end(JSON.stringify({ id, ok }))
        }
      } else {
        con.end(JSON.stringify({ id, err: 'NoSuchMethod: ' + method }))
      }
    })
  }
  async getSupportInfo(_) {
    return globalPrettier.getSupportInfo()
  }
  async getFileInfo({ path }) {
    const prettier = await get_prettier(path)
    const ignorePath = find_ignore_path(path)
    const { plugins, pluginSearchDirs } = await resolve_options(prettier, path, { editorconfig: false })
    const opts = { ignorePath, resolveConfig: true }
    if (plugins) opts.plugins = plugins;
    if (pluginSearchDirs) opts.pluginSearchDirs = pluginSearchDirs;
    return prettier.getFileInfo(path, opts)
  }
  async clearConfigCache(_) {
    await globalPrettier.clearConfigCache()
    for (const promise of prettierCache.values()) {
      const prettier = await promise.catch(() => null)
      if (prettier) await prettier.clearConfigCache();
    }
    return null
  }
  async formatHyriousFormat({ path, contents, force }) {
    const { format, getFileInfo } = await get_hyrious_format()
    const { ignored, tabSize } = getFileInfo(path)
    if (ignored && !force) return { ignored: true };
    return { formatted: format(path, contents, { tabSize }) }
  }
  async format({ path, contents, parser, cursor }) {
    const prettier = await get_prettier(path)
    const options = await resolve_options(prettier, path)
    // `filepath` is required for preserving <T> in .ts files instead of generating <T,>.
    // https://github.com/prettier/prettier/blob/724bb0c/src/language-js/print/type-parameters.js#L36-L48
    options.filepath = path
    options.parser = parser
    options.cursorOffset = cursor
    return prettier.formatWithCursor(contents, options)
  }
  ping(_) {
    return 'pong'
  }
}

async function main() {
  let server

  let prettierd = new Prettied((con, id) => {
    con.end(JSON.stringify({ id, err: 'quit' }))
    server.close(() => console.log(JSON.stringify({ ok: 'closed' })))
  })

  let { [PORT]: port, [HANDLE]: handler } = prettierd
  server = create_server(port, handler.bind(prettierd))

  let terminate = () => {
    server.close()
    exit(0)
  }
  process.on('SIGINT', terminate)
  process.on('SIGTERM', terminate)

  // check python process and exit if there's none
  if (!is_running(get_ppid())) {
    terminate()
  }
}

main().catch(() => exit(1))
