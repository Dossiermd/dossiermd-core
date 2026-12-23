import subprocess,sys,re,time,xml.etree.ElementTree as ET
A='adb'
def sh(*a,t=60): return subprocess.run([A,*a],capture_output=True,timeout=t).stdout
def dump():
    for _ in range(4):
        sh('shell','uiautomator','dump','/sdcard/u.xml'); x=sh('exec-out','cat','/sdcard/u.xml')
        try: return ET.fromstring(x)
        except ET.ParseError: time.sleep(2)
def nodes():
    r=dump(); out=[]
    for n in (r.iter('node') if r is not None else []):
        t=n.get('text') or n.get('content-desc'); b=list(map(int,re.findall(r'-?\d+',n.get('bounds'))))
        c=n.get('class').split('.')[-1]
        if t or n.get('checkable')=='true' or c=='EditText' or n.get('clickable')=='true': out.append((t,c,b,n.get('enabled') if n.get('checkable')!='true' else 'check:'+n.get('checked')))
    return out
def show():
    for t,c,b,e in nodes(): print(repr(t)[:110],c,b,'' if e=='true' else e)
def tap(b): sh('shell','input','tap',str((b[0]+b[2])//2),str((b[1]+b[3])//2))
for cmd in sys.argv[1:]:
    k,_,v=cmd.partition('=')
    if k=='show': show()
    elif k=='tap':
        m=[n for n in nodes() if n[0] and (n[0]==v)] or [n for n in nodes() if n[0] and v.lower() in n[0].lower()]
        print('tap',v,m[-1] if m else 'NOT FOUND'); m and tap(m[-1][2])
    elif k=='wait':
        for _ in range(20):
            if any(n[0] and v.lower() in n[0].lower() for n in nodes()): print('saw',v); break
            time.sleep(1.5)
        else: print('NEVER SAW',v); show()
    elif k=='checks':
        for n in nodes():
            if n[3]=='check:false': tap(n[2]); time.sleep(.5)
    elif k=='last2':
        for f,x in zip([n for n in nodes() if n[1]=='EditText'][-2:],v.split('|')):
            tap(f[2]); time.sleep(1.5); sh('shell','input','text',x); sh('shell','input','keyevent','111'); time.sleep(1.5)
    elif k=='xy': tap([int(q) for q in v.split(',')]*2)
    elif k=='field':
        i,_,s=v.partition(':'); f=[n for n in nodes() if n[1]=='EditText'][int(i)]; tap(f[2]); time.sleep(2); sh('shell','input','text',s.replace(' ','%s'))
    elif k=='text': sh('shell','input','text',v)
    elif k=='key': sh('shell','input','keyevent',v)
    elif k=='swipe': sh('shell','input','swipe','540','1700','540','700','600')
    elif k=='sleep': time.sleep(float(v))
    elif k=='shot': open(v,'wb').write(sh('exec-out','screencap','-p'))
