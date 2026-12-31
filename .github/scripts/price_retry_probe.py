import http.cookiejar, re, time, urllib.request, urllib.error, gzip
from html import unescape
UAS = {
 "safari": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
 "android": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
 "wechat": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.50(0x18003237) NetType/WIFI Language/zh_CN",
}
ITEMS=[("cpu-12100f","100032290852"),("cpu-9700x","100109234839"),("gpu-4060","100082407764"),("mb-b760m-bomber-d4","100051301777"),("ram-blade-32-d5","100088309790"),("psu-wd500k","100004925348"),("case-a4","100007000176")]
def title(html):
    m=re.search(r'<title[^>]*>(.*?)</title>',html,re.S|re.I); return re.sub(r'\s+',' ',unescape(m.group(1))).strip() if m else ''
def price(html):
    m=re.search(r'"jdPrice"\s*:\s*"([0-9]+(?:\.[0-9]+)?)"',html); return m.group(1) if m else None
def fetch(opener,url,ua,referer="https://m.jd.com/"):
    req=urllib.request.Request(url,headers={"User-Agent":ua,"Accept":"text/html,application/xhtml+xml,*/*;q=0.8","Accept-Language":"zh-CN,zh;q=0.9","Referer":referer})
    try:
        with opener.open(req,timeout=30) as r:
            raw=r.read()
            if r.headers.get('Content-Encoding')=='gzip': raw=gzip.decompress(raw)
            return r.status,r.geturl(),raw.decode('utf-8',errors='ignore')
    except Exception as e:
        return 0,'',str(e)
def no_cookie_opener(): return urllib.request.build_opener()
def cookie_opener():
    cj=http.cookiejar.CookieJar(); op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    st,fin,html=fetch(op,"https://m.jd.com/",UAS['safari'],"https://m.jd.com/")
    print(f"warmup m.jd.com: HTTP {st} cookies={[(c.name,c.domain) for c in cj][:6]}")
    return op
for iid,sku in ITEMS:
    url=f"https://item.m.jd.com/product/{sku}.html"
    print(f"\n=== {iid} {sku} ===",flush=True)
    pairs=[("safari-nocookie",no_cookie_opener(),UAS['safari'])]
    cop=cookie_opener(); pairs.append(("safari-cookie",cop,UAS['safari']))
    pairs.append(("android",no_cookie_opener(),UAS['android']))
    pairs.append(("wechat",no_cookie_opener(),UAS['wechat']))
    for name,op,ua in pairs:
        st,fin,html=fetch(op,url,ua); t=title(html); p=price(html)
        blocked=('京东验证' in t or 'risk_handler' in fin)
        print(f"  {name:16s} HTTP {st} title={t[:45]!r} price={p} blocked={blocked}",flush=True)
        if name=='safari-nocookie': time.sleep(2)
        else: time.sleep(1)
    time.sleep(3)
