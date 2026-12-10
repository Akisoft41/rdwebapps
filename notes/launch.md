# Launching a RemoteApp

`rdwebapps launch <slug>` reads the manifest entry, then the `.rdp` file
written by `refresh`, and starts FreeRDP with the translated arguments.

## Inputs

- `~/.local/share/rdwebapps/manifest.json` for the slug → `rdp_file` mapping;
- the `.rdp` file itself, parsed as `key:type:value` lines (the value is
  everything after the second colon, so it may contain colons);
- the account and feed from the configuration, and the password from the
  keyring.

Nothing is fetched from the network at launch time.

## Mapping

| `.rdp` key | FreeRDP argument |
|---|---|
| `full address` (+ `server port`) | `/v:<host>[:<port>]` |
| account from the configuration | `/u:DOMAIN\user` |
| password from the keyring | `/p:<password>` |
| `gatewayhostname` | `/gateway:g:<host>,u:<user>,d:<domain>,p:<password>,usage-method:<n>` |
| `gatewayusagemethod` | `usage-method:<value>`; `2` (detect) becomes `1` (always use the gateway) |
| `remoteapplicationprogram`, or `alternate shell` | `/app:program:<alias>` |
| `remoteapplicationcmdline` | `cmd:<command>` inside `/app:` |
| `remoteapplicationname` | `name:<display name>` inside `/app:` |
| `loadbalanceinfo` | `/load-balance-info:<value>` |
| `redirections.clipboard` | `+clipboard` or `-clipboard` |
| `redirections.printers` | `/printer` (all) or `/printer:<name>` (default/custom) |
| `redirections.directory` | `/drive:shared,<path>` |
| — | `/cert:tofu` |
| — | `/wm-class:rdwebapps-<slug>` |

The gateway reuses the account credential; a deployment needing distinct
gateway credentials is not supported yet (see `TODO.md`).

`gatewayusagemethod:i:2` means "detect": FreeRDP first tries to reach the
target locally. RD Web feeds name internal hosts (`VGRDSBRK803.VGASP.LOCAL`)
that a client outside the domain cannot resolve; FreeRDP then falls back to a
second connection to the gateway, which fails after its 15 s timeout. The
fallback stays broken with a longer timeout. Since the gateway is the only
usable path in that situation, `2` is sent as `1` (always use the gateway);
`0` (direct) and `1` are passed through as published.

## Invocation

`xfreerdp3 /args-from:stdin` is started with a pipe, and every argument is
written as one line. `/args-from` cannot be combined with any other argument,
which is also what keeps the password out of the process list: it only exists
in the pipe and in FreeRDP's memory.

The window is given `/wm-class:rdwebapps-<slug>`, the same value as the
launcher's `StartupWMClass`. The shell then associates the window with the
launcher and shows the launcher icon in the taskbar, instead of the icon the
server sends over RAIL (which is the same picture the feed publishes, or the
server's own choice for apps without one).

The child is started in a new session and is not waited for, so the launcher
returns immediately and the RemoteApp window survives the command.

`launch` requires an X display (`DISPLAY`); it refuses to start otherwise
with an explicit message instead of a FreeRDP failure.

## FreeRDP quirks

- No `/g:`, `/gu:`, `/gp:`, `/lb:` in FreeRDP 3.33: use the combined
  `/gateway:` and `/load-balance-info:` forms.
- Values are single argv elements: spaces are fine without quotes. Quoting a
  value after a prefix is rejected by the command-line parser ("Invalid quoted
  argument").
- `/app:` values cannot contain commas; gateway values escape `,`, `"` and
  `\` with a backslash.

## Launch log

Every launch appends to `~/.local/share/rdwebapps/launch.log` (mode `0600`,
rotated to `launch.log.1` past 1 MB): a `requested` line when `launch()` is
called, a `start` line before `xfreerdp3`, the client's own stdout and stderr,
and an `exit <code> after <n>s` line when it ends. A failure raised before the
client starts is logged as `failed: <reason>`.

The arguments are never logged, since they carry the password. The log is the
only place where a launch failure leaves a trace: when the management window
is started from the menu, the client's output has no terminal to go to.

## Redirections

Clipboard, printers and the shared directory come from the `redirections`
section of `config.json`, not from the `.rdp` file: the published file only
describes what the collection allows, the client decides.

- clipboard: `+clipboard` or `-clipboard`.
- printers: `/printer` for all local CUPS printers, `/printer:<name>` for the
  default printer (resolved with `lpstat -d`) or a named one. No default and
  no matching name mean no printer is redirected.
- directory: `/drive:shared,<path>`; the path is expanded, must be absolute,
  exist and contain no comma.

Smart cards, serial/parallel ports, USB devices and multi-monitor are still
ignored.
