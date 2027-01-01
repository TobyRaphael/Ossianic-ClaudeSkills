import urllib.request, urllib.parse, re
for ua in ("local-llm-skill/0.1", "Mozilla/5.0 (compatible; local-llm-skill/0.1)"):
    for url in ("https://html.duckduckgo.com/html/?", "https://lite.duckduckgo.com/lite/?"):
        req = urllib.request.Request(url + urllib.parse.urlencode({"q": "llama.cpp server moe cache"}), headers={"User-Agent": ua})
        try:
            r = urllib.request.urlopen(req, timeout=20)
            b = r.read().decode("utf-8", "replace")
            print(ua[:12], url[8:30], r.status, len(b), "result__a", len(re.findall("result__a", b)), "result-link", len(re.findall("result-link", b)), "anomaly", "anomaly" in b)
        except Exception as e:
            print(ua[:12], url, repr(e))
