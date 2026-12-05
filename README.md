# I made my own CAPTCHA lol

Self-hosted three-puzzle CAPTCHA, with optional rrweb and raw pointer recordings.

```sh
cp .env.example .env
# Set CAPTCHA_SECRET (openssl rand -hex 32), CONTACT_EMAIL and ALLOWED_ORIGINS.
docker compose up --build
```

Open http://127.0.0.1:5788. For public use, reverse-proxy this port over HTTPS. Set `ALLOWED_ORIGINS` to comma-separated exact origins of embedding sites (scheme + host + optional port). Do not expose the data or logs directories. The contact address is only returned after three distinct puzzles are solved.

## Embed in a form

```html
<form method="post">
  <!-- existing form fields and CSRF token -->
  <div data-myown-captcha></div>
  <script src="https://captcha.example.com/static/embed.js" defer></script>
  <button type="submit">Submit</button>
</form>
```

The iframe posts a verification token to its parent; the embed script places it in `captcha_response`. Verify on your server, never in browser JS. In embed mode the service returns a token rather than an email address.

## Django

```python
import requests
from django import forms
from django.conf import settings

class ContactForm(forms.Form):
    message = forms.CharField(widget=forms.Textarea)
    captcha_response = forms.CharField(widget=forms.HiddenInput, required=False)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        try:
            r = requests.post(settings.CAPTCHA_VERIFY_URL, json={
                "secret": settings.CAPTCHA_SECRET,
                "response": data.get("captcha_response", ""),
                "origin": settings.CAPTCHA_ORIGIN,
            }, timeout=5)
            r.raise_for_status()
            valid = r.json().get("success") is True
        except (requests.RequestException, ValueError):
            valid = False
        if not valid:
            raise forms.ValidationError("Please complete the CAPTCHA again.")
        return data
```

Set `CAPTCHA_VERIFY_URL` to `https://captcha.example.com/api/siteverify`, `CAPTCHA_ORIGIN` to the exact public origin of the Django site, and `CAPTCHA_SECRET` to the shared server secret. If rendering `{{ form }}`, omit the duplicate hidden field from the template (the embed script can reuse it). Tokens expire after five minutes and are consumed atomically; rerender the CAPTCHA if submission fails after redemption.

## Data

`data/captcha.sqlite3` (WAL) stores sessions, attempts, challenge versions/seeds, timestamps, input counts, recording paths and byte/event counts. `data/recordings/<session>/` contains concatenated Zstandard frames of JSONL for `rrweb`, `pointer`, and `events`. Use `zstd -dc file.jsonl.zst` to inspect them. `logs/captcha.log` mirrors attempt summaries. Abandonment is best-effort via beacon, with a server timeout as fallback. Wrong answers leave the attempt open; skipping replaces it and never increments progress.

Recordings are opt-in; rrweb masks inputs and excludes the reveal area. Pointer positions are not eye tracking. Treat recordings as private research data, set an appropriate retention policy and delete expired files and their metadata together.

## Limits

Nine puzzles adapted from the public stress-test suite, not a verbatim import. Client-visible challenge content and synthetic pointer traces are automatable; this is an effort gate, not proof of humanity. Add rate limits and request-size limits at the reverse proxy before public deployment. Recording upload is best-effort; abrupt tab closure can lose buffered events. No distributed workers, remote telemetry, or third-party runtime assets.
