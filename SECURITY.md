# Security

Home Brain is built so that a confused or manipulated model can do very little harm: the brain
holds no credentials and can reach only the gateway, and the gateway offers a short list of
typed routes that read family calendars, birthdays and the shopping list and write only to the
brain's own wiki, its own file library and the family group chat. Of files shared in Signal, only
calendar files, PDFs and pictures from listed senders are read, and nothing from them is kept until
the person who asked confirms. The gateway also opens web pages, but only ones a listed sender
linked to, only on public addresses (checked for every redirect), never on the machine that runs
the family's services, and without any login. Photos and scanned PDFs are opened in the brain, not
in the gateway, because the brain has no credentials and no way out; they are redrawn without
metadata before the model sees them. Text and pictures from outside go to the model in a call that
can only return text or a list for the family to confirm. What a family member wants is read from
their own message in a call that never sees such text and can only pick from a closed list; code
does it, asks before it changes or removes anything, and can undo it. With a hosted model, the provider sees
the text of every question to the model, and the photos and scans it is asked to read;
its API key stays in the gateway. See PLAN.md, sections 3 and 8.

## Reporting a problem

Please use GitHub's private vulnerability reporting on this repository ("Security" tab, "Report
a vulnerability"). Do not open a public issue for security problems.

## Never put these in an issue, pull request or log you share

- anything from `secrets/`, `.env` or `config/access.yaml`
- phone numbers, Signal group ids, addresses, names of family members
- real calendar entries, wiki pages, documents or chat messages
