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

### Request with curl

`curl` reads its configuration from standard input with `-K -`, which keeps
the password out of `argv`:

```bash
printf 'url = "%s"\nuser = "%s"\nsilent\nshow-error\nfail\nntlm\nhttp1.1\n' \
  "$FEED_URL" "$DOMAIN\\$USER:$PASSWORD" | curl -K -
```

In a curl configuration file, quoted strings escape `\` and `"`, so those
characters must be doubled in the account name and password.

`--http1.1` is required: NTLM does not work over HTTP/2.

## Expected feed format

XML of type "Workspace". Usual structure:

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

To check on the first real run:

- whether a default namespace is present (compare local names, not full
  tags);
- element order and case;
- possible full-desktop resources.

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
  '/g:rds.example.com' \
  '/u:EXAMPLE\alice' \
  '/p:...' \
  '/app:program:"||calc",cmd:"",name:"Calculator"' \
  '/lb:tsv://MS Terminal Services Plugin.1.ExampleCollection' \
  '/cert:tofu' \
  | xfreerdp3 /args-from:stdin
```

- `/args-from` cannot be combined with **any** other argument: everything
  must go through `stdin`.
- `/cert:tofu` accepts the internal broker certificate on first use and pins
  it afterwards. A gateway presenting a publicly trusted certificate needs
  nothing special; the broker endpoint is the strict one.
- The `/app:` syntax expects the alias with its leading pipes (`||calc`), and
  values containing spaces must be quoted.

## Known pitfalls

- **Web client**: "unexpected server authentication certificate" comes from
  the broker certificate not being imported into RD Web Access
  (`Import-RDWebClientBrokerCert`). It is not a client problem.
- **Aliases**: the feed publishes the real aliases; do not infer them from
  another tool or from the display name.
- **Purge**: on refresh, remove the `.desktop`, `.rdp` and icon files of
  applications that are no longer published, but only those prefixed
  `rdwebapps-`.
