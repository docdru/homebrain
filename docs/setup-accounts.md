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

**Sign-ins through OIDC need their own policy.** The `access_control` rules above apply to
forward auth only, not to Authelia's OpenID Connect provider. Forgejo and RustiCal sign the brain
in through OIDC, and each OIDC client has its own `authorization_policy` (default
`two_factor`). To let the brain sign in there with its password alone, define a policy that
makes an exception for that one user, and use it on those clients:

```yaml
identity_providers:
  oidc:
    authorization_policies:
      family_and_brain:
        default_policy: two_factor
        rules:
          - policy: one_factor
            subject: 'user:homebrain'
    clients:
      - client_id: forgejo           # your existing client entries, unchanged except:
        authorization_policy: family_and_brain
      - client_id: rustical
        authorization_policy: family_and_brain
```

Everyone else still needs two factors on those clients.

### What works behind Authelia's forward auth

Machine clients cannot complete Authelia's login page. That is true for phones' CalDAV apps and
Seafile's own desktop and mobile apps as well, so DAV and Seafile API paths usually already
bypass forward auth and rely on the service's own login. The gateway does the same by default:

| Service | Gateway logs in with |
|---|---|
| RustiCal | an app token of the brain's RustiCal account |
| Seafile | the brain's Seafile login (email and password) through `/api2/auth-token/` |
| GitQuire wiki | the brain's own Forgejo user (signed up through Authelia), with an access token for git |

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

## RustiCal (calendars, read only)

RustiCal shares calendars through groups: a group is a principal with its own calendars
(`/caldav/principal/<group>/<calendar>/`), and every member can use them. Members can read and
write; there is no read-only membership. The brain only reads group calendars; personal
calendars stay private.

1. **Account**: sign in to RustiCal's web UI once as the brain through Authelia (a private
   window). RustiCal creates the user on first OIDC sign-in when `allow_sign_up` is on. If your
   `[oidc]` section has `require_group`, the brain must pass it, or create the user with
   RustiCal's CLI instead.
2. **Membership**: make the brain a member of the family's RustiCal group. If memberships come
   from Authelia groups (`[oidc.assign_memberships]`), the brain is deliberately in no Authelia
   group, so add the membership once with RustiCal's CLI on the server.
3. **App token**: in RustiCal's web UI, signed in as the brain, create an app token.
   `secrets/rustical`: `<brain user>:<app token>`. DAV uses Basic auth with the user id and
   the token.
4. **`access.yaml`**: list the group calendars the brain should read:

   ```yaml
   calendars:
     - id: family
       url: https://dav.example.org/caldav/principal/<group>/<calendar>/
       credential: rustical
   ```

5. **Check access** before starting the gateway (this lists the calendars, it changes nothing):

   ```sh
   curl -u '<brain user>:<app token>' -X PROPFIND -H 'Depth: 1' \
     https://dav.example.org/caldav/principal/<group>/
   ```

   If that is refused, RustiCal may want the group login form `<user>$<group>` as the user name;
   then use that form in `secrets/rustical` too.

Membership lets the brain's token write to the group calendars. The gateway is what keeps them
read-only: its CalDAV client can only send `PROPFIND`, `REPORT` and `GET`, and there is no write
route.

### Contacts (birthdays, read only)

The brain reads birthdays from address books, not from RustiCal's birthday calendar: that one
shows 29 February only in leap years and silently leaves out contacts it can't use. The gateway
asks only for contacts with a birthday, passes on only the name and the date, and has no write
route. Someone born on 29 February is listed on 28 February in ordinary years.

**Find the address in RustiCal's web page.** Sign in, open **Addressbooks** and click the address
book. The browser's address has the two parts you need: whose it is, and the address book's ID
(which can differ from the name shown on the page):

```
browser:      https://dav.example.org/frontend/user/<owner>/addressbook/<address book ID>
access.yaml:  https://dav.example.org/carddav/principal/<owner>/<address book ID>/
```

`<owner>` is the group's ID for a shared address book, and the person's RustiCal user ID for
their own.

**Shared contacts** work with the brain's existing token when the address book belongs to a
group the brain is a member of. For a group `family` with an address book `shared`:

```yaml
contacts:
  - id: family                       # a label you choose
    url: https://dav.example.org/carddav/principal/family/shared/
    credential: rustical             # the brain's existing file, secrets/rustical
    visible_to: family
```

**Someone's own contacts** need an app token from their account. In this example, the person is
called `Alex` in `signal.senders`, and their RustiCal user ID is `alex.example`:

1. Alex signs in to RustiCal as themselves and opens **Profile**. The heading shows the user ID
   ("alex.example's Profile"). It is the ID they have in RustiCal, not their Signal name, number
   or UUID.
2. There, Alex creates an app token.
3. Put both on one line in a new file, `secrets/rustical-alex`: `alex.example:<app token>`.
4. Add the address book under `contacts:`:

   ```yaml
     - id: alex-contacts             # a label you choose
       url: https://dav.example.org/carddav/principal/alex.example/private/
       credential: rustical-alex     # the file name in secrets/
       visible_to: [Alex]            # the name from signal.senders, not the number or UUID
   ```

RustiCal can't limit a token to reading or to contacts, so this one could do anything in that
person's calendars and contacts; only the gateway holds it, and only to read the address book
listed. Deleting the token in RustiCal ends the access.

**Check an address** before starting the gateway. This changes nothing; curl asks for a password,
which is the app token. `207` means it works,
`401` that the user ID or token is wrong or the account has no access to that address book, and
`404` that there is no such address book:

```sh
curl -s -o /dev/null -w '%{http_code}\n' -u '<user ID>' -X PROPFIND -H 'Depth: 0' \
  https://dav.example.org/carddav/principal/<owner>/<address book ID>/
```

`visible_to` decides who is told. `family` means the group, the brief and its wiki page. A list
of names (as in `signal.senders`) means only those people, in their private chat with the brain;
someone who is in a shared address book too counts as shared.

Birthdays of today and tomorrow are in the brief. A message goes out at `REMINDER_TIME` a week
before and on the day (`BIRTHDAY_REMIND_DAYS=7,0`), `birthdays` lists the next ones, and
questions such as "when is Mia's birthday?" work too. After changing `access.yaml`, run
`docker compose down && docker compose up -d`, because a plain `up` keeps the old file.

Reminders do not need a calendar: they are action items in the brain's wiki (see below).

## Shopping list (ShopApp, read only)

The brain reads the family's [ShopApp](https://github.com/docdru/shopapp) through the MCP server
built into it: the list, the stock at home, and the stores and prices of known items. With a
hosted model, the provider sees what is used for an answer.

1. **In ShopApp**, switch on its access for a home AI: the account, `MCP_TOKEN` and `MCP_USER`,
   the nginx line and the check of the log. The steps are in
   [its deployment guide](https://github.com/docdru/shopapp/blob/main/deploy/README.md#home-ai).
   If you limit the nginx line to one address, it must be the one the gateway's requests come
   from. On the same server as ShopApp that is not your home's address; the nginx access log
   shows it.
2. **Save the token** in `homebrain`, without it landing in the shell history:

   ```sh
   read -rs TOKEN      # paste MCP_TOKEN, then press Enter; nothing is shown
   printf '%s\n' "$TOKEN" > secrets/shopapp; unset TOKEN
   ```

   Give the file the same owner and rights as the others in `secrets/`. On a server set up with
   [setup-server.md](setup-server.md):

   ```sh
   sudo chgrp 10001 secrets/shopapp && chmod 640 secrets/shopapp
   ```

3. **Add it to `config/access.yaml`**, with your app's address:

   ```yaml
   shopping:
     url: https://shop.example.org/api/mcp
     credential: shopapp               # the file secrets/shopapp
   ```

4. **Restart** with `docker compose down && docker compose up -d --build`, and write
   `shopping list` to the brain.

If it says it can't read the shopping app, `docker compose logs gateway | grep shopping` says why:

| Message | Likely reason |
|---|---|
| HTTP 401 | `secrets/shopapp` is not the app's `MCP_TOKEN` |
| HTTP 403 | the nginx line does not let the gateway's address in |
| HTTP 404 | the nginx line is missing, the address is wrong, or MCP is off in the app |
| a connection error | the gateway can't reach the app under its public name |

The app has only one kind of token, and it could change the list too. The gateway keeps it
read-only: its client can call only the app's two reading tools, and there is no write route. To
end the access, change or empty `MCP_TOKEN` in ShopApp.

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

## GitQuire wiki (the brain's own), through Forgejo

GitQuire signs people in with their Forgejo account, and Forgejo signs people in through
Authelia. The brain works the same way: its Authelia user becomes a Forgejo user, and Forgejo
repository permissions decide which wikis it can reach, like for any family member.

1. **Create the brain's Forgejo user**: sign in to Forgejo once as the brain (e.g.
   `hausgeist`) through Authelia. Forgejo creates the account on first sign-in, as it did for
   the family.
2. **Create its wiki**: a repository such as `brain-memory`, under an owner GitQuire allows.
   Give the brain's user **Write** access (Settings → Collaborators), the family write access as
   usual, and add it in GitQuire with **Add a wiki**, like any other wiki.
3. **Share family wikis, or not**: add the brain's user as a collaborator with **Read** on each
   family wiki it may see. Forgejo then refuses its writes there, and the gateway has no write
   route for shared wikis either, so they are read-only twice.
4. **Create a token for git**: signed in to Forgejo as the brain, open **Settings →
   Applications** and create an access token with **Specific repositories** (its own wiki and
   each shared family wiki) and repository **Read and write** (`write:repository`). Forgejo
   applies the account's own rights on top, so the token can write only where the account can,
   which is the brain's own wiki. The account signs in through Authelia and has no Forgejo
   password, and git over HTTPS needs a password or a token, so the token is its git login.
   When you share another wiki later, edit the token's repository list (or make a new token).
5. `secrets/forgejo`: `hausgeist:<token>`. In `access.yaml`, set `wiki.repo` to the own wiki's
   `https://` clone URL, add each shared wiki under `shared_wikis` with the same credential, and
   set `author_email` to the user's Forgejo no-reply address (`<user>@noreply.<your Forgejo
   host>` by default), so commits show as the brain's user.
6. Create the pages the brain uses in its own wiki, for example `Todos/Family.md` with a task
   list. The brain writes `Briefs/…`, `Notes/Inbox.md` and the todo pages, and nothing outside
   the `writable_prefixes` in `access.yaml`.

When someone asks the brain a question in the group, it searches its own wiki and the shared
wikis for matching lines and answers from those, naming the page.

**Reminders** live in the brain's wiki too. `remind: Friday 9:00 order the gift` adds
`- [ ] order the gift (Alex) due: 2026-12-26 at: 09:00` to `Notes/Reminders.md`. GitQuire shows
it in its action-item view (grouped by due date), and you can edit or tick it off there. The
brain posts every open item on that page that has a due date in the group at its time (`at:`), or at
`REMINDER_TIME` (09:00) on its day.

**Todos** can be done any day up to their last one, so one with a due date is posted at 18:00 a week
before and the evening before (`TODO_REMIND_DAYS=7,1`), while it is open, and at its `at:` time if it
has one. The brief lists it in its last week. If it is still open afterwards, the brain asks once.
`done <name>` ticks it off and `drop <name>` cancels it.

**Checklists in the family wiki** count too, read-only. Any open `- [ ]` item there with
`due: YYYY-MM-DD` gets into the brief and is posted before that day like a todo (`SHARED_DUE=all`, or `off`).
Items without a date never come up on their own: `todos` lists them with their page, and a
question to the brain ("Hausgeist, what do we still need for the ski trip?") gets the open
items that fit it. The brain can't change the family wiki, so these items are ticked off in
GitQuire, and `cancel reminder` refuses them.

A **comment on a checklist** says when it matters, for example `<!-- relevant from mid-January -->`
on the page, or a GitQuire comment thread there ("before every ski trip"). On days when the
comment fits, the brief lists that checklist's open items; once a day the model is asked only
"does this note mean the list matters today?". Questions to the brain see the comment next to
the items. Lists without a comment stay out of the brief.

GitQuire pulls about every 30 seconds, so the brain's pages appear within a minute, and the
family's edits reach the brain the same way.

If Forgejo's git paths sit behind Authelia forward auth, set `wiki.behind_authelia: true` and use
the `HeaderProxyAuthorization` setup above; the gateway then sends the Authelia login in
`Proxy-Authorization` and the token in `Authorization`. With Forgejo using Authelia only for
sign-in (OIDC), which is the usual setup, git over HTTPS needs nothing from Authelia.

Later, the same `homebrain` user can sign in to GitQuire and create a GitQuire agent token, if we
want the brain to use GitQuire's MCP tools (search, views, comments) instead of plain git.
