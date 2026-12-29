# Run Home Brain on a Mac

Tested target: a 16 GB Apple silicon MacBook Air. The model runs natively in Ollama (containers
on macOS cannot use the Apple GPU); the gateway, brain and Signal run in OrbStack.

## 1. Install OrbStack and Ollama

```sh
brew install --cask orbstack ollama
```

- In OrbStack's settings, limit memory to about 2–3 GB so the model keeps the rest.
- Open Ollama once so it runs in the background, then pull the model. Check the exact tag on
  ollama.com/library; Qwen 3.5 9B at Q4 fits a 16 GB machine:

  ```sh
  ollama pull qwen3.5:9b
  ```

- Keep the context small to save memory: in a terminal, `launchctl setenv OLLAMA_CONTEXT_LENGTH 8192`
  and restart Ollama.

OrbStack forwards `host.docker.internal` to the Mac's own localhost, so the gateway reaches
Ollama at `http://host.docker.internal:11434` without opening Ollama to the network.

**Colima instead of OrbStack** (fully open source): `brew install colima docker docker-compose`,
then `colima start --cpu 2 --memory 3`. Colima does not forward to the Mac's localhost, so
Ollama must listen beyond it: `launchctl setenv OLLAMA_HOST 0.0.0.0`, restart Ollama, and turn
on the macOS firewall so other machines cannot reach it.

## 2. Configure

```sh
git clone https://github.com/docdru/homebrain && cd homebrain
cp .env.example .env                                # time zone, brief time, model, page names
cp config/access.example.yaml config/access.yaml    # services and who may talk to the brain
```

The released images are built for servers with Intel or AMD processors, so the Mac builds its own:

```sh
echo 'COMPOSE_FILE=compose.yaml:compose.build.yaml' >> .env
```

Then create the brain's accounts and put their credentials in `secrets/`, following
[setup-accounts.md](setup-accounts.md), and register its Signal number with
[setup-signal.md](setup-signal.md).

## 3. Start and check

```sh
docker compose up -d --build
docker compose exec brain brain check-isolation    # brain reaches the gateway and nothing else
docker compose run --rm brain brain brief          # prints today's brief, sends nothing
docker compose run --rm brain brain brief --send   # sends it and saves the wiki page
docker compose logs -f gateway brain
```

The gateway's audit log is in its volume: `docker compose exec gateway tail /data/audit/audit.jsonl`.

## 4. The 07:00 brief and a sleeping laptop

If the Mac sleeps at 07:00, the brief goes out once it wakes, marked as late, until
`BRIEF_CUTOFF` (12:00 by default); after that the day is skipped. To wake the Mac shortly
before, when it is on power: `sudo pmset repeat wakeorpoweron MTWRFSU 06:55:00`.

To have it running around the clock instead, move it to a server: [setup-server.md](setup-server.md).

## Updating

```sh
git pull && docker compose up -d --build && docker compose pull signal && docker compose up -d signal
```

Keep the Signal image current: Signal stops accepting old clients after a few months.
