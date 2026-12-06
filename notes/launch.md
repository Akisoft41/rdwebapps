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
| `gatewayusagemethod` | `usage-method:<value>` (numeric, as published) |
| `remoteapplicationprogram`, or `alternate shell` | `/app:program:<alias>` |
| `remoteapplicationcmdline` | `cmd:<command>` inside `/app:` |
| `remoteapplicationname` | `name:<display name>` inside `/app:` |
| `loadbalanceinfo` | `/load-balance-info:<value>` |
| — | `/cert:tofu` |

The gateway reuses the account credential; a deployment needing distinct
gateway credentials is not supported yet (see `TODO.md`).

## Invocation

`xfreerdp3 /args-from:stdin` is started with a pipe, and every argument is
written as one line. `/args-from` cannot be combined with any other argument,
which is also what keeps the password out of the process list: it only exists
in the pipe and in FreeRDP's memory.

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

## Not forwarded yet

The `.rdp` also carries drive, printer, clipboard, smart-card and multi-monitor
redirections. They are ignored for now: `launch` only builds a working
connection. See `TODO.md`.
