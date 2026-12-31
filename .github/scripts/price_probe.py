import re, urllib.request, urllib.error, ssl
UA_M='Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1'
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
def fetch(url, ua=UA, timeout=30):
    req=urllib.request.Request(url,headers={'User-Agent':ua,'Accept':'text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8','Accept-Language':'zh-CN,zh;q=0.9'})
    try:
        with urllib.request.urlopen(req,timeout=timeout) as r:
            b=r.read(); return r.status, r.geturl(), b
    except urllib.error.HTTPError as e:
        return e.code, url, e.read()[:5000]
    except Exception as e:
        return 0, url, str(e).encode()
SKU='100059981739'
print('=== mobile item page ===')
code, final, b = fetch(f'https://item.m.jd.com/product/{SKU}.html', UA_M)
s=b.decode('utf-8',errors='ignore')
print('HTTP',code,'final',final,'bytes',len(b))
print('title',re.findall(r'<title>(.*?)</title>',s)[:1])
for key in ['"price"','"p":','"jdPrice"','"finalPrice"','"originalPrice"','"warePrice"','"skuPrice"','jdPrice','__NEXT_DATA__','pageConfig','wareBusiness','priceInfo','"salePrice"','price:' ]:
    ms=list(re.finditer(re.escape(key),s,re.I))
    print('\nKEY',key,'count',len(ms))
    for m in ms[:3]:
        print(' ',re.sub(r'\s+',' ',s[max(0,m.start()-160):m.start()+280])[:440])
print('\n=== mobile search endpoints ===')
for u in ['https://so.m.jd.com/ware/search.action?keyword=i5-12400F&enc=utf-8','https://so.m.jd.com/ware/search.action?keyword=i5-12400F','https://search.m.jd.com/shopping/priceSearch?keyword=i5-12400F']:
    code, final, b = fetch(u, UA_M, 25)
    t=b.decode('utf-8',errors='ignore')
    print('---',u,'\nHTTP',code,'final',final,'bytes',len(b),'title',re.findall(r'<title>(.*?)</title>',t)[:1])
    print('skuIds',re.findall(r'skuId["=:]+(\d{6,})',t)[:5])
    print('item links',re.findall(r'(?:item\.m\.jd\.com/product/|item\.jd\.com/)(\d+)\.html',t)[:5])
print('\n=== ZOL product page ===')
code, final, b = fetch('https://detail.zol.com.cn/cpu/index1471294.shtml', UA, 25)
s=b.decode('gbk',errors='ignore')
print('HTTP',code,'final',final,'bytes',len(b),'title',re.findall(r'<title>(.*?)</title>',s)[:1])
for key in ['price','参考价','报价','priceCurrent','lastPrice','priceInfo']:
    ms=[m.start() for m in re.finditer(key,s,re.I)]
    print('KEY',key,len(ms))
    for st in ms[:3]: print(' ',re.sub(r'\s+',' ',s[max(0,st-100):st+180])[:300])
