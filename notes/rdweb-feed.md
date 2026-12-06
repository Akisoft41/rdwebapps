# RD Web feed and FreeRDP launching

Technical notes for the implementation. Verified against a live RD Web
deployment on 2026-12-06, unless stated otherwise. Host and account names
below are placeholders.

## Feed

```
https://rds.example.com/RDWeb/Feed/webfeed.aspx
```

- **Windows authentication (NTLM)**: `WWW-Authenticate: NTLM` and
  `Negotiate`. No form.
- The direct URL answers `302` to `/RDWeb/FeedLogin/WebFeedLogin.aspx`, which
  returns `401` without credentials.
- Without authentication, the main portal `/RDWeb/Pages/` redirects to
  `en-US/Default.aspx` and uses a form (`DomainUserName`, `UserPass`), but
  that is not what the feed consumes.

### Login token

After the NTLM handshake, `WebFeedLogin.aspx` answers `200` with
`Content-Type: application/x-msts-webfeed-login; charset=utf-8` and a token in
the body (one line, no trailing CR/LF). That token is the value of the
`.ASPXAUTH` cookie:

1. `GET` the feed URL → `302` to `WebFeedLogin.aspx`;
2. `GET WebFeedLogin.aspx` with NTLM → `200`, body is the token;
3. `GET` the feed URL again with `Cookie: .ASPXAUTH=<token>` → `200` with the
   XML.

Every resource file (`.rdp`, icon) is then downloaded with the same cookie.
The token is a bearer credential: send it back only to the feed's own origin.
This is the cookie described in [MS-TSWP] ".ASPXAUTH Cookie".

[MS-TSWP]: https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-tswp/fd02fed4-7bab-4d3e-a7a1-639d4838d7ca

### Request with curl

`curl` reads its configuration from standard input with `-K -`, which keeps
the password out of `argv`:

```bash
cat <<'EOF' | curl -K - --output feed.xml --write-out '%{http_code}'
url = "https://rds.example.com/RDWeb/Feed/webfeed.aspx"
user = "EXAMPLE\\alice:p@ss"
header = "Accept: application/xml, text/xml;q=0.9, */*;q=0.1"
silent
show-error
location
max-redirs = 5
proto-redir = "=https"
ntlm
http1.1
connect-timeout = 15
max-time = 60
retry = 3
retry-delay = 2
retry-connrefused
retry-max-time = 120
EOF
```

In a curl configuration file, quoted strings escape `\` and `"`, so those
characters must be doubled in the account name and password.

`--http1.1` is required: NTLM does not work over HTTP/2.

Transient connection timeouts are retried (`retry = 3`, two seconds apart):
the perimeter occasionally drops rapid new connections during a refresh.

`--location` is required too: the unauthenticated request is answered with a
`302` toward `/RDWeb/FeedLogin/WebFeedLogin.aspx`, and that page is where the
`401` and the NTLM challenge arrive. Without following the redirect, curl
never sees a challenge.

Redirects are restricted to HTTPS. Statuses are read from `--write-out` while
the body goes to a temporary file, so a `401` can be reported as such instead
of looking like a malformed document.

The second request adds `cookie = ".ASPXAUTH=<token>"` and targets the feed
URL again.

## Feed schemas

Two shapes are met in practice; the parser handles both. A default namespace
may be present (compare local names, not full tags), the document may start
with a UTF-8 BOM, and the root may be `Workspace` or `ResourceCollection`.

### Inline content

```xml
<Workspace>
  <ResourceCollection>
    <Resource ID="..." Type="Microsoft.RemoteApp">
      <Title>Calculator</Title>
      <RDPFileContents>full address:s:...
gatewayhostname:s:rds.example.com
...
</RDPFileContents>
      <IconContents>iVBORw0KGgo...</IconContents>
    </Resource>
  </ResourceCollection>
</Workspace>
```

### Addresses only

The live deployment answers with a `ResourceCollection` root, without a
`Workspace` wrapper, and references the files instead of embedding them:

```xml
<ResourceCollection PubDate="..." SchemaVersion="1.0"
    xmlns="http://schemas.microsoft.com/termserv/2012">
  <Publisher Name="Example" ID="...">
    <Resources>
      <Resource ID="..." Alias="calc-Example" Title="Calculator" Type="RemoteApp">
        <Icons>
          <IconRaw FileType="Ico" FileURL="/RDWeb/Feed/rdp/calc.ico"/>
          <Icon32 FileType="Png" FileURL="/RDWeb/Feed/rdp/calc_32x32.png"/>
        </Icons>
        <HostingTerminalServers>
          <HostingTerminalServer>
            <ResourceFile FileExtension=".rdp" URL="/RDWeb/Feed/rdp/calc.rdp"/>
            <TerminalServerRef Ref="broker.example.com"/>
          </HostingTerminalServer>
        </HostingTerminalServers>
      </Resource>
    </Resources>
  </Publisher>
  <TerminalServers>
    <TerminalServer ID="broker.example.com" Name="broker.example.com"/>
  </TerminalServers>
</ResourceCollection>
```

- `Title` and `Type` are attributes here, children in the Workspace schema.
- `Type` is `RemoteApp` or `Desktop`; full desktops are skipped.
- File addresses are relative to the feed origin. Absolute addresses are
  accepted only on the same origin, because the cookie must not leak.
- `Icon32` (PNG) is preferred; `IconRaw` is an ICO and is currently ignored.
- The `.rdp` file is ASCII or UTF-8 with CRLF line endings.

## Useful `.rdp` keys

The `.rdp` content is `key:type:value` text. The keys of interest:

| Key | Use |
|---|---|
| `full address` | target host (the broker) |
| `gatewayhostname` | RD gateway |
| `gatewayusagemethod` | 1 = always, 2 = detection |
| `remoteapplicationmode` | 1 for a RemoteApp |
| `remoteapplicationprogram` | published alias, e.g. `\|\|calc` |
| `remoteapplicationcmdline` | arguments, e.g. `/u finance.mdb` |
| `remoteapplicationname` | display name |
| `loadbalanceinfo` | `tsv://MS Terminal Services Plugin.1.<collection>` |
| `alternate shell` | `\|\|calc` |

## FreeRDP launching

FreeRDP 3.33 accepts arguments on standard input, one per line:

```bash
printf '%s\n' \
  '/v:broker.example.com' \
  '/u:EXAMPLE\alice' \
  '/p:...' \
  '/gateway:g:rds.example.com,u:alice,d:EXAMPLE,p:...,usage-method:2' \
  '/app:program:||calc,cmd:/u finance.mdb,name:Calculator' \
  '/load-balance-info:tsv://MS Terminal Services Plugin.1.ExampleCollection' \
  '/cert:tofu' \
  | xfreerdp3 /args-from:stdin
```

- `/args-from` cannot be combined with **any** other argument: everything
  must go through `stdin`.
- `/cert:tofu` accepts the internal broker certificate on first use and pins
  it afterwards. A gateway presenting a publicly trusted certificate needs
  nothing special; the broker endpoint is the strict one.
- FreeRDP 3.33 has **no** `/g:`, `/gu:`, `/gp:` or `/lb:`. The gateway is one
  combined option `/gateway:g:<host>,u:<user>,d:<domain>,p:<password>,
  usage-method:<n>` and load balancing is `/load-balance-info:<value>`.
- `usage-method` accepts the numeric value found in the `.rdp` file (`2` =
  detect), which avoids guessing how the words map to it.
- Values are single argv elements, so spaces need **no quoting**. Quoting
  after a prefix (`program:"..."`) makes FreeRDP log "Invalid quoted
  argument": quotes are only accepted around a whole option value.
- `/app:` values cannot contain commas. `/gateway:` values escape `,`, `"` and
  `\` with a backslash, and FreeRDP unescapes them.

## Known pitfalls

- **Web client**: "unexpected server authentication certificate" comes from
  the broker certificate not being imported into RD Web Access
  (`Import-RDWebClientBrokerCert`). It is not a client problem.
- **Aliases**: the feed publishes the real aliases; do not infer them from
  another tool or from the display name.
- **Purge**: on refresh, remove the `.desktop`, `.rdp` and icon files of
  applications that are no longer published, but only those prefixed
  `rdwebapps-`.
