import sys,glob,re,datetime as D,xml.etree.ElementTree as ET,collections
def load(d,g):
    out={}
    for p in glob.glob(f'{d}/reports/{g}/*.xml'):
        try: r=ET.parse(p).getroot()
        except Exception: continue
        for s in ([r] if r.tag=='testsuite' else r.iter('testsuite')):
            t=s.get('timestamp'); tot=sum(float(c.get('time') or 0) for c in s.iter('testcase'))
            out[s.get('name')]=(t,tot,sum(1 for _ in s.iter('testcase')))
    return out
import os
for g,free in [l.split() for l in open('pairs.txt')]:
    a,b=load('gcp',g),load(free,g); ks=[k for k in a if k in b and b[k][1]>5]
    print('##',g,'suites',len(a),len(b),'gcp',round(sum(a[k][1] for k in ks)),'s free',round(sum(b[k][1] for k in ks)),'s')
    rows=sorted((a[k][0] or '',k) for k in ks)
    bk=collections.OrderedDict()
    for t,k in rows:
        w=t[:15]+'0'; x=bk.setdefault(w,[0,0]); x[0]+=a[k][1]; x[1]+=b[k][1]
    print('by gcp start time (10 min): '+'; '.join(f'{w[11:]} {x[0]:.0f}/{x[1]:.0f}={x[0]/x[1]:.1f}' for w,x in bk.items()))
    for t,k in sorted(rows,key=lambda r:-a[r[1]][1])[:14]: print(f'  {t[11:16]} {a[k][1]:7.0f} {b[k][1]:7.0f} x{a[k][1]/b[k][1]:.1f} {k.split(".")[-1]}')
print('usage every 5 min: t mem disk cpu waitcpu waitio')
L=[l.split('\t') for l in open('gcp/usage.tsv')]; 
for i in range(0,len(L),60):
    c=L[i:i+60]; print(D.datetime.utcfromtimestamp(int(c[0][0])).strftime('%H:%M'),c[0][1],*(round(sum(float(r[j]) for r in c)/len(c)) for j in range(2,7)),'maxio',max(float(r[6]) for r in c))
