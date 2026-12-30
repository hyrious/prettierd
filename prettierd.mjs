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

function resolve_export(exp) {
  if (typeof exp === 'string') return exp
  if (Array.isArray(exp)) {
    for (const item of exp) {
      const found = resolve_export(item)
      if (found) return found
    }
    return null
  }
  if (exp && typeof exp === 'object') {
    for (const key of ['import', 'node', 'default']) {
      if (key in exp) {
        const found = resolve_export(exp[key])
        if (found) return found
      }
    }
  }
  return null
}

// Fallback for ESM-only packages whose "exports" omit "require"/"default".
function resolve_esm_package(specifier, fromFile) {
  const parts = specifier.split('/')
  const pkgName = specifier.startsWith('@') ? parts.slice(0, 2).join('/') : parts[0]
  const rest = specifier.startsWith('@') ? parts.slice(2).join('/') : parts.slice(1).join('/')
  const subpath = rest ? './' + rest : '.'
  let dir = dirname(fromFile)
  let prev = null
  while (prev !== dir) {
    const pkgDir = join(dir, 'node_modules', pkgName)
    const pkgJson = join(pkgDir, 'package.json')
    if (existsSync(pkgJson)) {
      try {
        const pkg = JSON.parse(readFileSync(pkgJson, 'utf8'))
        let target = null
        if (pkg.exports) {
          const hasSubpaths = typeof pkg.exports === 'object' && !Array.isArray(pkg.exports) &&
            Object.keys(pkg.exports).some(k => k.startsWith('.'))
          const entry = hasSubpaths ? pkg.exports[subpath] : (subpath === '.' ? pkg.exports : null)
          target = resolve_export(entry)
        } else if (subpath === '.') {
          target = pkg.module || pkg.main || 'index.js'
        }
        if (target) {
          const resolved = resolve(pkgDir, target)
          if (existsSync(resolved)) return resolved
        }
      } catch {}
      return null
    }
    prev = dir
    dir = dirname(dir)
  }
  return null
}

function resolve_package(specifier, fromFile) {
  try {
    return createRequire(fromFile).resolve(specifier)
  } catch (err) {
    if (err?.code === 'ERR_PACKAGE_PATH_NOT_EXPORTED') {
      return resolve_esm_package(specifier, fromFile)
    }
    return null
  }
}

function find_node_modules_parent(filePath) {
  let dir = dirname(filePath)
  let prev = null
  while (prev !== dir) {
    if (existsSync(join(dir, 'node_modules'))) return dir
    prev = dir
    dir = dirname(dir)
  }
  return null
}

function resolve_plugins(plugins, filePath, configFile) {
  const candidates = []
  if (filePath && isAbsolute(filePath)) candidates.push(filePath)
  if (configFile && isAbsolute(configFile) && dirname(configFile) !== dirname(filePath || '')) {
    candidates.push(configFile)
  }
  if (existsSync(defaultRoot)) candidates.push(join(defaultRoot, 'loader.cjs'))

  return plugins.map(plugin => {
    if (typeof plugin !== 'string' || isAbsolute(plugin) || plugin.startsWith('file://')) {
      return plugin
    }
    for (const fromFile of candidates) {
      const resolved = resolve_package(plugin, fromFile)
      if (resolved) return resolved
    }
    const globalRoot = get_npm_root()
    if (globalRoot && globalRoot !== defaultRoot) {
      const resolved = resolve_package(plugin, join(globalRoot, 'loader.cjs'))
      if (resolved) return resolved
    }
    return plugin
  })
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

// hfmt is optional. Keep the error in case someone asks for it later.
const hfmt = go(import_global('@hyrious/format'))
const { default: globalPrettier } = await import_global('prettier').catch(err => {
  console.log(JSON.stringify({ err: String(err) }))
  exit(1)
})

const prettierCache = new Map()

async function get_prettier(filePath) {
  if (!filePath || !isAbsolute(filePath)) return globalPrettier
  const resolved = resolve_package('prettier', filePath)
  if (!resolved) return globalPrettier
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
    const configFile = prettier.resolveConfigFile ? await prettier.resolveConfigFile(path) : null
    options.plugins = resolve_plugins(config.plugins, path, configFile)
  }
  if (prettier.version?.startsWith('2.') && options.pluginSearchDirs === undefined && isAbsolute(path)) {
    const nmParent = find_node_modules_parent(path)
    if (nmParent) options.pluginSearchDirs = [nmParent]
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
    if (plugins) opts.plugins = plugins
    if (pluginSearchDirs) opts.pluginSearchDirs = pluginSearchDirs
    return prettier.getFileInfo(path, opts)
  }
  async clearConfigCache(_) {
    await globalPrettier.clearConfigCache()
    for (const promise of prettierCache.values()) {
      const prettier = await promise.catch(() => null)
      if (prettier) await prettier.clearConfigCache()
    }
    return null
  }
  async formatHfmt({ path, contents, force }) {
    const [mod, err] = await hfmt
    if (err) throw err;
    const { format, getFileInfo } = mod
    const { ignored, tabSize } = getFileInfo(path)
    if (ignored && !force) return { ignored: true };
    return { formatted: format(path, contents, { tabSize }) }
  }
  async format({ path, contents, parser, cursor }) {
    const prettier = await get_prettier(path)
    const config = await resolve_options(prettier, path)
    // `filepath` is required for preserving <T> in .ts files instead of generating <T,>.
    // https://github.com/prettier/prettier/blob/724bb0c/src/language-js/print/type-parameters.js#L36-L48
    const options = { ...config, filepath: path, parser, cursorOffset: cursor }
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
