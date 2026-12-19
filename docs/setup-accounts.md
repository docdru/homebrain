# The brain's accounts

The brain gets its own accounts, like a family member, and the family shares with it what it
should see. All credentials go into `secrets/` (git-ignored) and are referenced by file name in
`config/access.yaml`. Use example names below; nothing real belongs in this repository.

## Authelia user

Create a user `homebrain` with a long random password:

```sh
openssl rand -base64 36                       # the password; keep it only in secrets/
docker run --rm authelia/authelia:latest authelia crypto hash generate argon2 --password '<password>'
```

Add it to Authelia's users file (or your LDAP) with the hash, and a group such as `bots`.

**No TOTP for the brain.** A TOTP secret would sit next to the password on the same machine, so
it is a second copy of the same secret, not a second factor. Instead, give this one user a
`one_factor` rule, limited to the hosts it needs, above your general rules (Authelia uses the
first rule that matches):

```yaml
access_control:
  default_policy: deny
  rules:
    - domain: ['dav.example.org', 'files.example.org']
      subject: 'user:homebrain'
      policy: one_factor
    # … your existing rules, e.g. two_factor for everyone else
```

Authelia's regulation (ban after failed logins) applies to this user as to everyone.

### What works behind Authelia's forward auth

Machine clients cannot complete Authelia's login page. That is true for phones' CalDAV apps and
Seafile's own desktop and mobile apps as well, so DAV and Seafile API paths usually already
bypass forward auth and rely on the service's own login. The gateway does the same by default:

| Service | Gateway logs in with |
|---|---|
| RustiCal | an app token of the brain's RustiCal account |
| Seafile | the brain's Seafile login (email and password) through `/api2/auth-token/` |
| GitQuire wiki | a git deploy key (GitQuire signs people in through GitHub or Forgejo, not Authelia) |

**If a service is behind forward auth for the brain too**, let the gateway authenticate to
Authelia with a header. Configure the authz endpoint your proxy uses with the
`HeaderProxyAuthorization` strategy first:

```yaml
server:
  endpoints:
    authz:
      forward-auth:            # or auth-request / ext-authz, whichever your proxy uses
        implementation: ForwardAuth
        authn_strategies:
          - name: HeaderProxyAuthorization
            schemes: [Basic]
          - name: CookieSession
```

Then put `homebrain:<password>` in `secrets/authelia`, add `authelia: {credential: authelia}`
to `access.yaml`, and set `behind_authelia: true` on that service. The gateway sends the
Authelia login in `Proxy-Authorization` and the service's own credentials in `Authorization`.
Do not use the default `HeaderAuthorization` strategy here: it reads the same `Authorization`
header that Seafile tokens and DAV app tokens use. Header logins count as one factor, which
the rule above allows.

## RustiCal (calendar, read only)

1. Sign in to RustiCal as `homebrain` (through Authelia if RustiCal uses OIDC).
2. Create an app token in RustiCal's settings.
3. Share the family calendar(s) with the brain (RustiCal shares by group).
4. `secrets/rustical`: `homebrain:<app token>`; in `access.yaml`, the calendar's collection URL.

RustiCal has no read-only sharing, so this token could write. The gateway's CalDAV client can
only send `PROPFIND`, `REPORT` and `GET`, which keeps the brain read-only.

## Seafile (the brain's own library)

1. Create the brain's Seafile account. If accounts are created through Authelia OIDC, sign in
   once as `homebrain`, then give the account a Seafile password in the admin panel
   (System Admin → Users), because the API login needs one. Alternatively paste an API token
   as `token:<token>`.
2. As the brain, create a library (e.g. "Home Brain") with two folders: `Inbox` (the family
   drops documents here) and `Brain` (the only folder the brain may write to).
3. Share the library with the family members, read-write.
4. `secrets/seafile`: `<login email>:<password>`; in `access.yaml`, the library id (from the
   library's URL, `/library/<id>/…`).

## GitQuire wiki (the brain's own)

1. Create a private repository for the brain's wiki (e.g. `homebrain-wiki`) on the Git host your
   GitQuire uses, give the family write access, and add it as a wiki in GitQuire.
2. Create a deploy key that can push to this one repository:

   ```sh
   ssh-keygen -t ed25519 -N "" -C homebrain-wiki -f secrets/wiki_deploy_key
   ssh-keyscan github.com > secrets/wiki_known_hosts      # or your Forgejo host
   ```

   Add `secrets/wiki_deploy_key.pub` to the repository's deploy keys with write access.
3. Create the pages the brain uses, for example `Todos/Family.md` with a task list. The brain
   writes `Briefs/…`, `Notes/Inbox.md` and the todo pages, and nothing outside the
   `writable_prefixes` in `access.yaml`.

GitQuire pulls about every 30 seconds, so the brain's pages appear within a minute, and the
family's edits reach the brain the same way. Commits are authored as "Home Brain".
