# Security

Home Brain is built so that a confused or manipulated model can do very little harm: the brain
holds no credentials and can reach only the gateway, and the gateway offers a short list of
typed routes that read family calendars, birthdays and the shopping list and write only to the
brain's own wiki, its own file library and the family group chat, and to the wiki of a wiki chat
if you set one up (see below). Of files shared in Signal, only
calendar files, PDFs and pictures from listed senders are read, and nothing from them is written to
the wiki until the person who asked confirms. Signal stores the files it receives; the gateway
deletes them after a day, and those of messages it does not accept at once. The gateway also opens web pages, but only ones a listed sender
linked to, only on public addresses (checked for every redirect), never on the machine that runs
the family's services, and without any login. The gateway reads the text of a PDF in a process of its
own, with a limit on time and memory. Photos and scanned PDFs are opened in the brain, not in the
gateway, because the brain has no credentials and no way out; they are redrawn without metadata
before the model sees them. Text and pictures from outside go to the model in a call that
can only return text or a list for the family to confirm. What is new in the file library's inbox
gets a short version under the morning brief, without links and marked as not checked; the model that
writes the brief does not see it. What a family member wants is read from
their own message in a call that never sees such text and can only pick from a closed list; code
does it, asks before it changes or removes anything, and can undo it. With a hosted model, the provider sees
the text of every question to the model, and the photos and scans it is asked to read;
its API key stays in the gateway, which also limits the calls a day. See PLAN.md, sections 3 and 8.

The gateway listens only on the network it shares with the brain, and answers only who shows a token
that the two share through a volume of their own. Signal is on a network with the gateway alone.

A wiki chat (`wiki_chats` in `access.yaml`) is a Signal group about one wiki, and there the model is
freer: it decides itself what to read and which pages to change. The gateway keeps the two sides
apart where it can: it listens there only to the people listed for it, answers go only to that group,
and a wiki listed there can't also be the brain's own or a shared one. The model can only draft a
change. The brain's code shows the difference and writes it after a plain "yes" from one of these
people, and the gateway refuses it if a page has changed since. The gateway can't see whether there
was a "yes", so a brain that was taken over could write to that wiki; git keeps every older version.

## Known limits

- **Everyone in the Signal group of a wiki chat can read the answers**, also those who are not listed
  under `people`. Signal decides who is in the group, not the gateway.
- **The brain keeps private birthdays private, not the gateway.** An address book with names under
  `visible_to` is for those people's private chats. The gateway hands its birthdays to the brain for
  that, and can't tell what the brain then does with them.
- **Signal's own API has no login.** Other containers can't reach it, but programs on the same
  machine can, unless its firewall stops them (docs/setup-server.md, part 4).
- **A phone number under `senders` goes with the number**, also to a new owner. List account ids (UUIDs).

## Reporting a problem

Please use GitHub's private vulnerability reporting on this repository ("Security" tab, "Report
a vulnerability"). Do not open a public issue for security problems.

## Never put these in an issue, pull request or log you share

- anything from `secrets/`, `.env` or `config/access.yaml`
- phone numbers, Signal group ids, addresses, names of family members
- real calendar entries, wiki pages, documents or chat messages
