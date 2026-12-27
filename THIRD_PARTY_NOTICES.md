# Third-party notices

- The Windows x64 terminal uses the unmodified, Microsoft-signed `conpty.dll` and `OpenConsole.exe` from [Microsoft.Windows.Console.ConPTY 1.25.261218001](https://www.nuget.org/packages/Microsoft.Windows.Console.ConPTY/1.25.261218001), distributed under the [MIT license](native/conpty-x64/LICENSE).

- The terminal uses Microsoft's unmodified [Cascadia Mono](https://github.com/microsoft/cascadia-code) and Cascadia Mono Italic fonts from Windows Terminal, distributed under the [SIL Open Font License 1.1](static/fonts/CASCADIA-LICENSE.txt).

- The embedded terminal uses [xterm.js](https://github.com/xtermjs/xterm.js) 6.0.0 with its fit, search, serialize, Unicode 11, WebGL and web links add-ons. Exact versions and MIT notices are in [the bundled licenses](static/vendor/xterm/LICENSE.txt). The browser build forwards the page's style nonce when it creates its four dynamic style elements. Its DOM renderer applies foreground and background colors with `style.setProperty` to support the workbench's Content Security Policy.

- The country flag sprite is assembled from [Flagpedia bitmap flags](https://flagpedia.net/download/images). Flagpedia lists these images as public domain.
- The built-in emoji catalog is derived from the [Unicode Emoji 18.0 data](https://www.unicode.org/Public/18.0.0/emoji/emoji-test.txt) and [Unicode CLDR Chinese annotations](https://github.com/unicode-org/cldr-json). The data is distributed under the [Unicode License V3](UNICODE-LICENSE.txt).
- Emoji rendering uses the 2D COLRv1 font from [Google Noto Emoji for Unicode 18.0](https://github.com/googlefonts/noto-emoji/releases/tag/v2026-09-24-unicode18_0), distributed under the [SIL Open Font License](static/fonts/NOTO-EMOJI-LICENSE.txt).
- Claude Code, Codex, Gemini CLI, and Antigravity are names of third-party products. The public distribution uses original, generic badges to identify supported products. Their names are used to identify compatibility.
- Python, Windows Terminal, Xray, and the Agent CLIs are installed separately and governed by their own terms.

- README screenshots depict [Claude Code](https://code.claude.com/docs/en/overview), [Codex](https://openai.com/codex/), and [Google Antigravity](https://antigravity.google/press/) product marks to identify the corresponding Agent rows. These marks belong to their respective owners and are outside this project's MIT license.
