# Run Home Brain on a server, with a hosted open model

For a Linux server that is always on. The gateway, brain and Signal run there; the model runs at a
provider that offers open models through an OpenAI-compatible API, so the server needs no GPU.
Part 3 moves an existing installation from the Mac.

**What changes for your privacy.** Calendar entries, notes, wiki text and documents that the brain
uses for an answer go to the provider. The credentials in `secrets/` and the Signal keys are on
the server, so whoever has root there, or its disk, has them.

You need Docker 28 or newer with the Compose plugin (`docker version`, `docker compose version`).
No port has to be opened: nothing here listens to the internet.

## 1. Set up the server

On the server:

```sh
git clone https://github.com/docdru/homebrain && cd homebrain
```

Copy your configuration from the Mac. In the Mac's `homebrain` folder, with `SERVER` set to how you
reach the server by ssh:

```sh
SERVER=you@server.example.org
scp .env "$SERVER:homebrain/.env"
scp config/access.yaml "$SERVER:homebrain/config/access.yaml"
scp secrets/* "$SERVER:homebrain/secrets/"
```

If the Mac's `.env` has the line `COMPOSE_FILE=compose.yaml:compose.build.yaml`, delete that line on
the server: it runs the released images and builds nothing.

Without a Mac installation, start from the example files as in [setup-mac.md](setup-mac.md),
step 2.

## 2. Connect the hosted model

You need three things from the provider: the base URL, the exact model name and an API key.

For Infomaniak (looked up in December 2026, not tested by this project):

- The key is an API token with the scope `ai-tools`, made in the Infomaniak Manager.
- The base URL is `https://api.infomaniak.com/2/ai/<product id>/openai/v1`. The Manager shows the
  product ID under AI Tools.
- One of the model names is `google/gemma-4-31B-it`. The command below lists the current ones.

On the server, in `homebrain`, save the key without it landing in the shell history:

```sh
read -rs KEY        # paste the key, then press Enter; nothing is shown
printf '%s\n' "$KEY" > secrets/llm
```

List the models, with your base URL:

```sh
printf 'Authorization: Bearer %s' "$KEY" | curl -sS -H @- "https://llm.example.org/v1/models"
unset KEY
```

Replace the `llm` part of `config/access.yaml`:

```yaml
llm:
  url: https://llm.example.org/v1    # your base URL
  models: [provider/model-name]      # exactly as listed
  credential: llm                    # the file secrets/llm
```

Set the same name in `.env`: `BRAIN_MODEL=provider/model-name`.

To let the brain read photos of letters and scanned PDFs, give it a second model that can see
pictures. It only copies out their text; `BRAIN_MODEL` does everything else and stays as it is
(Infomaniak lists `mistralai/Mistral-Small-4-119B-2603` with image input, but
`google/gemma-4-31B-it` as text only). Put its name in `.env` too:
`BRAIN_IMAGE_MODEL=provider/image-model`. It must be in the `models` list above too, e.g.
`models: [provider/model-name, provider/image-model]`. The provider then sees those pictures.
Without it, the brain says that it can't read them.

Let the gateway (group 10001 in its container) read the files, and nobody else on the server:

```sh
sudo chgrp -R 10001 secrets config/access.yaml
chmod 750 secrets && chmod 640 secrets/* config/access.yaml && chmod 600 .env
```

Test the model before moving anything. This starts only the gateway, not Signal, and sends a few
invented questions:

```sh
docker compose up -d gateway
docker compose run --rm --no-deps brain brain check-model
```

Each line should start with `ok` (or `skip` for pictures, if you set no image model). If one says
`FAIL`:

| Message | Likely reason |
|---|---|
| HTTP 401 or 403 | the key is wrong or lacks the right scope |
| HTTP 402 | no credit left at the provider |
| HTTP 404 | wrong base URL or product ID, or an unknown model name |
| HTTP 400 or 422 | the provider refuses a field. Set `BRAIN_REASONING=` (empty) in `.env` and test again |
| HTTP 429 | too many requests; wait a minute |
| daily limit of model calls | `max_calls_per_day` under `llm` in `access.yaml` is used up until midnight |
| empty model response, thinking | the model thinks first; raise `BRAIN_THINK_TOKENS` |
| invalid structured output | the model or provider does not follow the JSON format; try another model |
| pictures: wrong date | the model can't see pictures; choose another `BRAIN_IMAGE_MODEL` |
| model not allowed | the name is missing from `models` in `access.yaml` |
| gateway not reachable | `docker compose logs gateway` says why it refuses to start |

### Does it understand the family?

`check-understanding` sends the model several hundred invented messages in English and German and
compares what it makes of them with what was meant. It costs a few cents. The calls go out one by one,
at half the rate the provider allows (or 30 a minute if it doesn't say), so the running brain can still
answer. At 30 a minute the whole test takes about 40 minutes and `--times 1`, which asks each
message once instead of three times, about 13. It says how long it will take. After "too many
requests" it waits and asks again. Ctrl-C stops it and shows the result so far.
Nothing in the chat uses this yet; the result decides whether it can.

```sh
docker compose run --rm --no-deps brain brain check-understanding --times 1
docker compose run --rm --no-deps brain brain check-understanding
```

It ends with `passed` or `not passed`, and lists what went wrong. The line about family chatter
has no limit: an unneeded answer does no harm if the group is mostly for the brain. The same goes
for an unneeded "Shall I?"; only what the brain would do without a yes counts as harm. A third of the messages are kept
back and only counted.

### Can it work with its pages?

`check-assistant` tries the next way of working, where the model looks up and changes the brain's
pages in free steps instead of picking from a list of actions. It gives the model invented pages and
requests, and compares the pages afterwards with what they should be. As in a private chat, a quick
step first sorts out plain questions and what the brain can't do. Your real pages are neither
read nor changed. It takes about five to ten minutes:

```sh
docker compose run --rm --no-deps brain brain check-assistant
```

If it ends with `passed`, you can switch this on for private chats: set `BRAIN_FREE_STEPS=private` in
`.env` and run `docker compose up -d brain`. `off` is the way back. Simple requests and questions stay
as fast as before. Everything else takes some model calls more, up to two minutes. The brain then
changes its pages at once, says exactly what changed, and `undo` takes it back; it asks first if a
request is unclear or a lot would be lost. It keeps the last messages of a private chat for half an
hour, for follow-ups, until you ask it to forget them.

`BRAIN_FREE_STEPS=all` switches it on in the group too. A message to the brain, by name, by mention or as a
reply, works as in a private chat. After `answer all`, the brain also takes up messages without its name
that sound like a request to it, but then it asks "Shall I?" before every change. The group has a chat of
its own, so nothing from a private chat shows up there. Everyone can go on from what was said, but only
the person who asked for a change can say yes to it or `undo` it. Versions up to 1.0.3 don't know
`all` and don't start with it, so set `private` before you go back to one of them.

Your own messages are the better test. Put some in a file under `local/`, which git ignores, one
per line as `expected | message`. The top of
[understanding_cases.txt](../brain/src/brain/understanding_cases.txt) explains the form. The model's
provider sees them, like any chat message.

```sh
mkdir -p local && nano local/my-messages.txt
docker compose run --rm --no-deps -T brain brain check-understanding --only-own < local/my-messages.txt
```

The output then has your messages in it, so don't post it in a public issue.

`docker compose logs gateway` also shows whether your calendars and wikis are reachable from the
server.

## 3. Move from the Mac

**Never let the Mac and the server run the same Signal number at the same time.** Signal's
encryption keys change with every message. Two running copies get out of step, and messages are
lost. The steps below stop the Mac first and keep it stopped.

**If `.env` names folders** (`GATEWAY_DATA`, `BRAIN_DATA`, `SIGNAL_DATA`; part 4) on one of the
computers, the commands below need a change there, because they are written for Docker volumes:

- To copy and compare (steps 4 and 5), write the folder's full path in place of `homebrain_$v`.
- To delete, remove the folder instead of the volume, for example `sudo rm -r data/signal` in
  `homebrain`. `docker volume rm` does not touch folders: it says "No such volume" and the data stays.

1. **On the server**, stop the test and delete its data, so the copy starts from nothing. Only do
   this before the move; afterwards these volumes hold the real data.

   If you started everything and not only the gateway, first check that Signal has no account
   here. This must print `[]`:

   ```sh
   docker compose exec -T signal curl -s localhost:8080/v1/accounts
   ```

   Then:

   ```sh
   docker compose down
   docker volume rm homebrain_gateway_data homebrain_brain_data homebrain_signal_data
   ```

   "No such volume" is fine for data that was never there. Data in folders is still there: delete
   those folders as described above.

2. **On the Mac**, stop everything and check that nothing is left:

   ```sh
   docker compose down        # never with -v: that deletes the data
   docker compose ps -a       # must list nothing
   ```

3. **On the Mac**, block it from starting again by accident:

   ```sh
   echo 'COMPOSE_FILE=moved-to-server.yaml' >> .env
   ```

   That file does not exist, so every `docker compose` command here now stops with an error.

4. **On the Mac**, copy the three volumes: the gateway's audit log and state, the brain's memory of
   what it already sent, and the Signal account. The copy refuses to write into a volume that
   already has data.

   ```sh
   set -o pipefail
   for v in gateway_data brain_data signal_data; do
     docker run --rm -v "homebrain_$v:/from:ro" alpine:3 tar -C /from -cf - . |
       ssh "$SERVER" "docker run --rm -i -v homebrain_$v:/to alpine:3 sh -c 'test -z \"\$(ls -A /to)\" || { echo not empty >&2; exit 1; }; tar -C /to -xpf -'" &&
       echo "$v copied" || echo "$v FAILED"
   done
   ```

   **If your ssh account may not use Docker** ("permission denied while trying to connect to the
   docker API"), copy files instead. They contain the Signal keys, so they are readable only by you
   and deleted at the end. On the Mac:

   ```sh
   mkdir -m 700 move
   for v in gateway_data brain_data signal_data; do
     docker run --rm -v "homebrain_$v:/from:ro" alpine:3 tar -C /from -cf - . > "move/$v.tar" &&
       echo "$v packed" || echo "$v FAILED"
   done
   scp -r move "$SERVER:"
   ```

   On the server, in the home folder of that account, with `sudo` if your account needs it for
   Docker:

   ```sh
   chmod 700 move
   for v in gateway_data brain_data signal_data; do
     sudo docker run --rm -i -v "homebrain_$v:/to" alpine:3 sh -c \
       'test -z "$(ls -A /to)" || { echo not empty >&2; exit 1; }; tar -C /to -xpf -' \
       < "move/$v.tar" && echo "$v copied" || echo "$v FAILED"
   done
   ```

   After step 5 shows the same lines, delete the files on both: `rm -r move`.

5. **On both**, compare the copies. The three lines must be the same on the Mac and the server:

   ```sh
   for v in gateway_data brain_data signal_data; do
     docker run --rm -v "homebrain_$v:/d:ro" alpine:3 \
       sh -c 'cd /d && find . -type f -exec sha256sum {} + | sort | sha256sum'
   done
   ```

   If one copy failed or differs, remove that volume (`docker volume rm homebrain_…`) or folder on
   the server and repeat step 4; the volumes already copied report "not empty" and stay as
   they are.

6. **On the server**, start it:

   ```sh
   docker compose up -d
   docker compose exec brain brain check-isolation
   docker compose run --rm brain brain brief      # prints today's brief, sends nothing
   docker compose logs -f gateway brain signal
   ```

   Compose may warn that the volumes were "not created by Docker Compose". That is expected.

7. Write `help` in the family group. When Hausgeist answers, the move is done.

   If it stays silent, run the account check from step 1 again. `[]` means the Signal account was
   not copied: Signal then starts without an error, but no message ever arrives.

**Going back.** Until step 6, delete the `COMPOSE_FILE` line from the Mac's `.env` and start it
there again. After step 6 the Mac's copy of the Signal account is out of date: stop the server,
remove the Mac's three volumes or folders and copy them back the same way in the other direction.

**Cleaning up.** After a week or so without problems, delete the old Signal keys on the Mac:
`docker volume rm homebrain_signal_data`, or the folder that `SIGNAL_DATA` names in the Mac's `.env`.

## 4. Look after it

- **Updates:** `git pull && docker compose pull && docker compose up -d`, or from the phone with
  tap-deploy (part 5). Downloading by hand does not check the signature; tap-deploy does.
- **Signal** is not part of a release. Keep its image current, because Signal stops accepting old
  clients after a few months: `git pull && docker compose pull signal && docker compose up -d signal`.
- **Trying unreleased code:** build it from the checkout. The build has an image name of its own and
  the running brain stays as it is:

  ```sh
  docker compose -f compose.yaml -f compose.build.yaml build brain
  docker compose -f compose.yaml -f compose.build.yaml run --rm --no-deps brain brain check-model
  ```
- **After editing `access.yaml`:** `docker compose down && docker compose up -d`.
- **Services on the same server:** if the calendar or wiki runs on this server too, the gateway
  reaches it by its public name, like any client. If that times out, the server's firewall blocks
  containers from its own public address.
- **A local model later:** point `llm` in `access.yaml` back to Ollama, remove `credential`, and
  change `BRAIN_MODEL`. Part 3 works for moving to a box at home, too.

### Close Signal's API to other programs on the server

Signal's container has an API without a login. Other containers can't reach it, and nothing outside
the server can. If other services run on the server too, close it to them as well, as root:

```sh
iptables -I OUTPUT -o hb-signal -p tcp --dport 8080 -j REJECT
```

The gateway still reaches Signal, because traffic between containers does not pass this rule. It is gone
after a restart of the server, so add it to the server's own firewall setup. While you register a
number ([setup-signal.md](setup-signal.md)), take it out: the same command with `-D` instead of `-I`.

### Folders instead of Docker volumes

A fourth volume, `homebrain_brain_token`, holds only the token between gateway and brain. It needs no
backup: the gateway makes a new one if it is gone.

The data is in three Docker volumes, unless `.env` names a folder:

| `.env` | Folder | Volume without it | Owner |
|---|---|---|---|
| `GATEWAY_DATA` | `./data/gateway` | `homebrain_gateway_data` | 10001 |
| `BRAIN_DATA` | `./data/brain` | `homebrain_brain_data` | 10001 |
| `SIGNAL_DATA` | `./data/signal` | `homebrain_signal_data` | 1000 |

The `./` matters: without it, Compose takes the name for a volume. Git ignores `data/`.

**With existing data**, move it before you change `.env`. Otherwise the services start empty, and
Signal has no account but still looks healthy. In `homebrain` on the server, as root; leave out of
both loops what is in a folder already:

```sh
docker compose stop
mkdir -p data && chmod 700 data
for s in gateway brain signal; do
  mkdir -p "data/$s"
  docker run --rm -v "homebrain_${s}_data:/from:ro" -v "$PWD/data/$s:/to" alpine:3 sh -c \
    'test -z "$(ls -A /to)" || { echo not empty >&2; exit 1; }; cp -a /from/. /to/' &&
    echo "$s copied" || echo "$s FAILED"
done
```

Only if every line says `copied`:

```sh
for s in gateway brain signal; do
  echo "$(echo "$s" | tr a-z A-Z)_DATA=./data/$s" >> .env
done
docker compose up -d
docker compose exec -T signal curl -s localhost:8080/v1/accounts
```

The last command must show the brain's number. Keep the old volumes for a few days, then remove them
with `docker volume rm` and the names from the table. Never start Signal from the old volume again:
its keys are out of date by then.

**On a new installation**, create the folders before the first start, with the owners from the table,
and name them in `.env`. Without the last three lines, the data still goes into volumes. In
`homebrain`, as root:

```sh
mkdir -p data && chmod 700 data
install -d -o 10001 -g 10001 data/gateway data/brain
install -d -o 1000 -g 1000 data/signal
echo 'GATEWAY_DATA=./data/gateway' >> .env
echo 'BRAIN_DATA=./data/brain' >> .env
echo 'SIGNAL_DATA=./data/signal' >> .env
```

### Back up

The commands are the same for volumes and folders, because they ask Docker where the data is. The
stack stops for a moment, so that nothing changes during the copy. As root, in `homebrain`:

```sh
B=~/homebrain-backup-$(date +%F)
mkdir -m 700 "$B"
docker compose stop
save() { docker run --rm --volumes-from "homebrain-$1-1:ro" alpine:3 tar -C "$2" -cf - . > "$B/$1.tar" && echo "$1 saved" || echo "$1 FAILED"; }
save gateway /data
save brain /data
save signal /home/.local/share/signal-cli
tar -cpf "$B/settings.tar" .env config/access.yaml secrets && echo "settings saved"
docker compose start
```

The backup holds the Signal keys and every credential, so store it encrypted. Losing Signal's data
means registering the number again. If the server's own backup copies files, it can take `data/`
directly, but only while the stack is stopped; for volumes, use the commands above.

### Restore

In a checkout of this repository, as root, with `B` set to the backup's folder:

```sh
tar -xpf "$B/settings.tar"
docker compose down
```

Then make room, because a restore into existing data would mix the two. With folders, move the old
data aside: `mv data data.old`. With volumes, remove them once you are sure of the backup:
`docker volume rm homebrain_gateway_data homebrain_brain_data homebrain_signal_data`. Then:

```sh
mkdir -p data && chmod 700 data
docker compose create
load() { docker run --rm -i --volumes-from "homebrain-$1-1" alpine:3 tar -C "$2" -xpf - < "$B/$1.tar" && echo "$1 restored" || echo "$1 FAILED"; }
load gateway /data
load brain /data
load signal /home/.local/share/signal-cli
docker compose up -d
docker compose exec -T signal curl -s localhost:8080/v1/accounts
```

The last command must show the brain's number.

**Restore Signal only if its data is lost.** Its keys change with every message, so an older copy can
lose messages. To bring back only the brain from a folder, for example, with `B` and `load` from above:

```sh
docker compose rm -sf brain
mv data/brain data/brain.old
docker compose create brain
load brain /data
docker compose up -d brain
```

## 5. Update from the phone with tap-deploy

[tap-deploy](https://github.com/docdru/tap-deploy) installs a release only if this repository's
release workflow built and signed it. It first copies the brain's database, and goes back to the
version before if the new one does not become healthy.

It can only copy files below the folder of the compose file, not in a Docker volume, so move the
brain's data into a folder once. In `homebrain` on the server, as root:

```sh
git pull
docker compose pull gateway brain
docker compose stop brain
mkdir -p data && chmod 700 data
install -d -m 700 -o 10001 -g 10001 data/brain
docker run --rm -v homebrain_brain_data:/from:ro -v "$PWD/data/brain:/to" alpine:3 cp -a /from/. /to/
echo 'BRAIN_DATA=./data/brain' >> .env
docker compose up -d gateway brain
```

This also moves both from a local build to the released images, so that tap-deploy can tell which
version runs. Keep the old volume until the brain has run for a few days, then
`docker volume rm homebrain_brain_data`. The gateway and Signal can stay in their volumes; part 4 says
how to move them too.

The app in tap-deploy's `helper.toml`:

```toml
[apps.homebrain]
title = "Hausgeist"
dir = "/opt/homebrain"                 # the folder with compose.yaml
services = ["gateway", "brain"]

[apps.homebrain.update]
workflow = "docdru/homebrain/.github/workflows/release.yml"
images = { gateway = "ghcr.io/docdru/homebrain-gateway", brain = "ghcr.io/docdru/homebrain-brain" }
backup = ["data/brain/brain.sqlite"]
```

- Leave `health_url` out: nothing here has a port on the server, and both images check themselves. The brain counts as healthy after its first full round of work.
- Leave `signal` out of `services`: its log shows phone numbers, and tap-deploy can't update it.
- `.env` must not set `COMPOSE_FILE`: Compose would ignore the file in which tap-deploy pins the
  version, and newer versions of tap-deploy refuse it.
- Start from a released image. It carries its version, while tap-deploy can't tell how old a local
  build is.
- `compose.yaml` and `.env` must belong to root, and so must every folder above them.
- An update replaces the images only. If a release needs a newer `compose.yaml`, run `git pull`
  first.

**Making a release:** push a tag like `v1.2.3` on main. The workflow `release` builds both images
with the tag `1.2.3` (and moves `latest` there), and signs them. It then
creates a GitHub release that lists the titles of the pull requests since the last version, which
tap-deploy shows before an update. The list is public, so keep names and private details out of the
titles. You can edit the text on GitHub at any time.
