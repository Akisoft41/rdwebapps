# Configuration and keyring

## File

`~/.config/rdwebapps/config.json` (or under `$XDG_CONFIG_HOME`), mode `0600`:

```json
{
  "feed_url": "https://rds.example.com/RDWeb/Feed/webfeed.aspx",
  "domain": "EXAMPLE",
  "username": "alice",
  "category": "RemoteApps"
}
```

Written atomically: temporary file in the same directory, `fsync`, then
`os.replace`. The file is not a secret, but it is not world-readable either.
`login` only updates its own keys and keeps the others (such as `category`).

## Feed address

Accepted on `login --feed`:

| Input | Normalized to |
|---|---|
| `rds.example.com` | `https://rds.example.com/RDWeb/Feed/webfeed.aspx` |
| `https://rds.example.com` | same |
| `https://rds.example.com/RDWeb` | same |
| `https://rds.example.com/RDWeb/Feed` | same |
| full `.../webfeed.aspx` | unchanged |

Rules:

- no scheme means `https://`;
- the scheme must be `https`;
- credentials (`user:pass@`) are rejected: they belong in the keyring;
- query and fragment are rejected;
- host lowercased, port kept, trailing slash dropped;
- any other path is rejected rather than guessed.

The feed path is `/RDWeb/Feed/webfeed.aspx`, as published by RD Web Access.
A deployment under another virtual directory is not supported yet.

## Account

`login --user` accepts:

- `DOMAIN\user` → `domain` and `username` stored separately;
- `user@domain` → kept whole in `username`, `domain` empty (UPN);
- bare `user` → `--domain` or an interactive question fills the domain.

The keyring account is `DOMAIN\user`, or the bare user name without a domain.

## Keyring

One entry only, holding just the password:

| Attribute | Value |
|---|---|
| `service` | `rdwebapps` |

The account and the feed live in `config.json`, not in the keyring, so
changing either of them keeps the password. The label is
`rdwebapps: DOMAIN\user`, for readability in Seahorse.

Older versions keyed the entry by account and feed. `lookup_password` finds
such an entry once, copies it under the new single key and clears the old one
on first use.

The password is written on `secret-tool store`'s standard input, never on its
command line. After storing, `login` reads the secret back with
`secret-tool lookup` and compares it before writing the configuration: a
keyring that silently fails is caught immediately.

Inspect an entry without printing the secret:

```bash
secret-tool search service rdwebapps | grep -v '^secret = '
```

`secret-tool lookup` and `secret-tool search` both print the secret in clear:
`lookup` prints only the secret, `search` prints it among the attributes.
Filtering the `secret = ` line keeps the metadata. Entries created by `login`
never contain a newline (the input is read line by line), so filtering that
single line is enough. In a graphical session, Seahorse ("Passwords and
Keys") shows the same metadata and only reveals the secret on request.

Remove the entry:

```bash
secret-tool clear service rdwebapps
```

## Menu category

`category` is the display name of the menu category that groups the
applications:

- absent → `RemoteApps`;
- `""` → no custom category; launchers fall back to `Network;` and the two
  generated files are removed;
- any other value → used as the category label, spaces and accents included.

The technical category name stays `RDWebApps`; only the label changes, so the
menu include never depends on user text.

## Redirections

`redirections` decides what is shared with the remote session. The `.rdp`
file's `redirectclipboard`, `redirectprinters` and `drivestoredirect` keys are
ignored: they describe defaults, not obligations.

```json
"redirections": {
  "clipboard": true,
  "printers": "none",
  "printer_name": "",
  "directory": null
}
```

- `clipboard`: share the clipboard (`+clipboard` / `-clipboard`).
- `printers`: `none`, `default`, `all` or `custom`.
  - `default` resolves the CUPS default with `lpstat -d`; when none is
    configured, no printer is redirected.
  - `custom` uses `printer_name`, which must exist in CUPS; otherwise no
    printer is redirected and a warning is printed.
  - `all` redirects every local CUPS printer.
- `directory`: one local directory shared as the `shared` drive. `~` is
  expanded, the path must be absolute, exist, and contain no comma. `null` or
  an empty string means nothing is shared.

Defaults when the section or a key is missing: clipboard on, no printer, no
directory. The Account dialog edits the same values.

## Non-interactive use

`login` needs a terminal for the interactive questions and the password
(`getpass`). For scripts, pass the options and `--password-stdin`:

```bash
printf '%s\n' "$PASSWORD" | rdwebapps login --feed rds.example.com \
  --user 'EXAMPLE\alice' --password-stdin
```

The password still never appears in `argv`. The single trailing newline from
`printf` is stripped; the rest of the line is taken as-is.

## Server password change

`change-password` (and the GUI dialog) changes the account's Windows password
through the RD Web portal page, not through the feed. The page address is
derived from the configured feed URL: the `/Feed/webfeed.aspx` suffix is
replaced by the portal prefix plus `/RDWeb/Pages/en-US/password.aspx`. A feed
address outside a `/RDWeb` virtual directory is refused; the language folder
is the default `en-US` one. Only HTTPS and the portal's own origin are used.

The POST sends the four fields of the portal form, urlencoded in the body:
`DomainUserName` (the configured `DOMAIN\user`), `UserPass` (the current
password from the keyring), `NewUserPass` and `ConfirmNewUserPass`.

The password is sent once. No automatic retry is made: a wrong current
password counts as a failed logon on the domain and could trip the account
lockout policy.

Response handling, verified on the live page for the error path:

- a visible `tr1` row on the returned page, or a redirect with
  `Error=PasswordSuccess`, means success;
- visible error rows map to explicit messages: `tr2` empty new password,
  `tr3` mismatch, `tr4` change not allowed for the account, `tr5` domain
  complexity/history rules, `trErrorIncorrectCredentials` refused account or
  current password;
- redirects with `Error=FailedLogon`, `ComplexityFailed`,
  `FailedBlankPassword`, `FailedPasswordMatch` or `FailedGeneric` map to the
  same messages; an unknown code is reported with its code;
- a redirect to another host is refused; a same-origin redirect without an
  error is fetched once with GET and checked the same way;
- `tr5` and the `ComplexityFailed` code also cover password history and
  minimum password age: a password changed fewer than the domain's minimum
  age ago (often one day) cannot be changed again until then;
- any other status or an unrecognized page is an error, and the keyring is
  left untouched.

## Password change log

Each attempt appends a sanitized line to
`~/.local/share/rdwebapps/password.log` (mode 0600, rotated to `.1` above
1 MB):

- account, page address, new password metadata: length, number of lowercase,
  uppercase, digits and symbols and number of classes, plus whether the new
  password equals the current one — never a character or hash;
- HTTP status, `Location` header, response body length;
- visible page rows and their warning text, or the `Error=` code;
- result (`succeeded` markers, failure reasons) and keyring update.

The POST body and headers, cookies and any password value are never written.
The log is written before and after each network step, so a failed attempt
leaves its full context there even when the GUI only shows the error message.

Only after success is the new password stored in the single keyring entry
and read back; a keyring that does not return it is reported.

The generator is `generate_password()` in the core: length 8 to 64 (default
20), lowercase, uppercase, digits and symbols, with defaults on for the first
three. It uses `secrets`, keeps at least one character from every selected
category, and its symbols are ASCII without space, quotes, backslash or
apostrophe. Non-interactive use:

```bash
printf '%s\n' "$NEW_PASSWORD" | rdwebapps change-password --password-stdin
```
