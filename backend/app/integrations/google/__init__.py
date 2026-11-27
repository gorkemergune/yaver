"""Google: Gmail read only (has the follow-up's contact replied?) and Calendar both ways.

- auth.py      OAuth (desktop client, PKCE), the encrypted token, refreshing it
- api.py       the REST calls (one httpx2 client; tests swap the transport)
- mail.py      follow-up replies: sender / subject / date / a short snippet, never the body
- calendar.py  the two-way calendar sync (the owner of an event wins a conflict)
- login.py     `python -m app.integrations.google.login start|status|sync|logout`
"""
