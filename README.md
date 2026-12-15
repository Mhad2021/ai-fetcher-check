# ai-fetcher-check

Can ChatGPT, Claude and Perplexity actually read your page? One command, no dependencies.

```bash
python3 ai_fetcher_check.py https://yoursite.com/pricing
```

No Python handy? The robots.txt half runs in your browser: [AI crawler checker](https://whichaisent.com/tools/ai-crawler-checker/). There's also an [llms.txt checker](https://whichaisent.com/tools/llms-txt-checker/).

It checks two things that often disagree:

1. **What your robots.txt says**, bot by bot, for that exact page. It covers OpenAI, Anthropic and Perplexity's training crawlers, search crawlers and live fetchers, plus Google-Extended, Applebot-Extended and CCBot. It follows RFC 9309: exact user-agent groups, longest match wins, and Allow wins a tie.
2. **What your server actually does** when a plainly labelled, non-browser client asks for the page, `robots.txt`, `sitemap.xml` and `llms.txt`. It records the status code, Cloudflare's `cf-mitigated: challenge` header, the size and the visible text length, so an "open but empty" page gets caught. It then asks for the page again through curl with the same user agent.

## Why both clients?

When we ran this on directory sites, the two honest clients didn't always get the same answer.

On one site, curl got a 403 challenge on the homepage and an article. Python, sending the same user agent from the same machine a minute apart, got the full article with 8,561 characters of text. So that site was judging the connection itself, not the name in the request.

That matters because each AI fetcher has its own client. "My robots.txt allows ChatGPT-User" and "my page loads in curl" are both weaker evidence than they look.

## Example output

```
https://example.com/guide  (2026-12-15T20:35:25Z)

Fetched as our own named client (not as any AI bot):
  page         OPEN                   128,262 bytes; 8,561 visible chars
  robots.txt   OPEN                   175 bytes
  sitemap.xml  OPEN                   2,323 bytes
  llms.txt     OPEN                   2,203 bytes
  page (curl)  status 403             same user agent, different client; cf-mitigated: challenge

robots.txt rules for this page, per AI bot:
  NO  GPTBot             OpenAI       training                                      disallowed (own group)
  ok  OAI-SearchBot      OpenAI       search index                                  allowed (own group)
  ok  ChatGPT-User       OpenAI       live fetch                                    allowed (own group)
  ...
```

## What it deliberately does not do

It never sends GPTBot's, ClaudeBot's or any other company's user agent. Pretending to be their bot proves little anyway: many sites and CDNs verify those bots by IP range, so a fake GPTBot gets a different answer from the real one.

**The final proof is your own server or CDN logs.** Look for real `ChatGPT-User`, `OAI-SearchBot`, `Claude-User` or `PerplexityBot` requests on the pages you care about, and check what status they got.

## Bot cheat sheet

| Token | Company | Job | Blocking it means |
|---|---|---|---|
| GPTBot | OpenAI | training | your pages aren't used to train future models |
| OAI-SearchBot | OpenAI | ChatGPT search index | you can drop out of ChatGPT search results |
| ChatGPT-User | OpenAI | live fetch when a user asks | ChatGPT can't open your page mid-answer |
| ClaudeBot | Anthropic | training | |
| Claude-SearchBot | Anthropic | search index | |
| Claude-User | Anthropic | live fetch | |
| PerplexityBot | Perplexity | search index | |
| Perplexity-User | Perplexity | live fetch | |
| Google-Extended | Google | robots.txt token for Gemini training and grounding, not a separate crawler | |

You can block training and still allow search and live fetches. Many sites do exactly that.

## Options

```
python3 ai_fetcher_check.py URL [URL ...] [--json] [--delay SECONDS]
```

It exits with code 1 if any page isn't open, so it can run in CI after a CDN or WAF change.

## Limits

- One request per file, from one machine, at one moment. Bot protection can change with your IP, time of day or a new firewall rule, so check on more than one date.
- Visible text length is a rough count: tags and scripts stripped. A page that only renders with JavaScript will look nearly empty, and AI fetchers that don't run JavaScript see it the same way.

## About

Built by [Which AI Sent](https://whichaisent.com). We track which visits and leads actually come from ChatGPT, Gemini, Perplexity and Claude, and this is the check we kept running by hand. MIT licensed. Issues and pull requests are welcome.
