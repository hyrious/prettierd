# Sublime Text Plugin Prettierd

[Prettier](https://prettier.io) integration for Sublime Text 4 with fast, non-blocking _Format on Save_.

## Features

- Formats files in a background daemon without blocking Sublime Text.
- Uses your project's local Prettier and plugins when available, with global fallback.
- Optional [`@hyrious/format`](#using-hyriousformat) for JavaScript and TypeScript.

## Requirements

- [Sublime Text 4](https://www.sublimetext.com). Sublime Text 2/3 are not supported, but PRs are welcome.
- `node` available in `PATH`.
- `prettier` installed globally:

  ```bash
  npm i -g prettier
  ```

  A project-local `prettier` will be preferred when formatting files, if present.

You don't have to install [JsPrettier](https://github.com/jonlabelle/SublimeJsPrettier) to use this plugin.

## Installation

### Install via Package Control

1. Open the Command Palette (<kbd>Ctrl/CMD + Shift + P</kbd>) and run `Package Control: Add Repository`.
2. Paste this link:

   ```
   https://github.com/hyrious/prettierd
   ```

3. Run `Package Control: Install Package` and select `prettierd`.

### Install Manually

1. Download and extract the [zip file](https://github.com/hyrious/prettierd/archive/main.zip) into your Sublime Text Packages directory.

   > You can open that folder via **Menu - Preferences - Browse Packages…**.
   > On Windows it is `%AppData%\Sublime Text\Packages`.

2. Rename the extracted directory from `prettierd-main` to `prettierd`.

### Install using Git

1. Go to your Sublime Text Packages directory.
2. Run `git clone https://github.com/hyrious/prettierd`.

## Usage

By default, files are formatted on save only in projects with a Prettier config file (e.g. `.prettierrc`). Run `Preferences: Prettier` from the Command Palette to change this or other settings.

Other available commands:

| Command                 | Description                          |
| ----------------------- | ------------------------------------ |
| `Prettier: Format`      | Format the current file manually.    |
| `Prettier: Restart`     | Restart the prettier daemon.         |
| `Prettier: Clear Cache` | Clear cached Prettier configuration. |
| `Preferences: Prettier` | Open plugin settings.                |

Press <kbd>Ctrl/CMD + K</kbd> then <kbd>S</kbd> to save the current file without formatting.

## Local Prettier and plugins

If your project has a local `node_modules/prettier`, it is used automatically instead of the global installation. Plugins listed in your Prettier configuration are also resolved from the project first, then from the global npm root.

So you can install project-specific plugins locally:

```bash
npm i -D prettier-plugin-tailwindcss
```

Installing plugins globally still works as a fallback. After installing or upgrading Prettier or a plugin, run `Prettier: Restart`.

## Using @hyrious/format

If you'd like to use [hfmt](https://github.com/hyrious/format) for JavaScript and TypeScript, install it globally first:

```bash
npm i -g @hyrious/format
```

Then set `"@hyrious/format": true` in `Preferences: Prettier` and run `Prettier: Restart`. Use the same command after updating hfmt.

Now saving a `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.mts`, or `.cts` file formats it with hfmt. `Prettier: Format` uses hfmt for these files too, while Prettier still handles the others.

To use hfmt in one project only, leave it off in `Preferences: Prettier` and add this to your `.sublime-project` file:

```json
{
  "settings": {
    "@hyrious/format": true
  }
}
```

You can also do the opposite and set it to `false` there to use Prettier in that project.

hfmt picks up indentation from `.editorconfig` and skips files in `.hfmtignore` and `.gitignore` on save. `Prettier: Format` can still format them.

## Vendors

[diff-match-patch](https://github.com/google/diff-match-patch) - Apache-2.0 License

## License

MIT @ [hyrious](https://github.com/hyrious)
