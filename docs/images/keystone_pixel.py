"""Draws the pixel art at the top of the README. Needs Pillow: cd docs/images && python keystone_pixel.py"""
import math, random
from PIL import Image
W,H=320,160; FPS=12; N=108
def c(h): return tuple(int(h[i:i+2],16) for i in (0,2,4))
SKY=[c(x) for x in "14102b 1e1640 2f1f58 4a2a6e 71347c a34379 d65b6c f38460 ffb066 ffd98a".split()]
INK=c("120d24"); BAYER=[[0,8,2,10],[12,4,14,6],[3,11,1,9],[15,7,13,5]]
FONT={k:v.split() for k,v in {
'A':"01110 10001 10001 11111 10001 10001 10001",'C':"01111 10000 10000 10000 10000 10000 01111",
'E':"11111 10000 10000 11110 10000 10000 11111",'F':"11111 10000 10000 11110 10000 10000 10000",
'I':"111 010 010 010 010 010 111",'K':"10001 10010 10100 11000 10100 10010 10001",
'N':"10001 11001 10101 10011 10001 10001 10001",'O':"01110 10001 10001 10001 10001 10001 01110",
'R':"11110 10001 10001 11110 10100 10010 10001",'S':"01111 10000 10000 01110 00001 00001 11110",
'T':"11111 00100 00100 00100 00100 00100 00100",'U':"10001 10001 10001 10001 10001 10001 01110",
'V':"10001 10001 10001 10001 10001 01010 00100",'Y':"10001 10001 01010 00100 00100 00100 00100",
'1':"010 110 010 010 010 010 111",'3':"11110 00001 00001 01110 00001 00001 11110",'5':"11111 10000 11110 00001 00001 10001 01110",
'2':"01110 10001 00001 00110 01000 10000 11111",'!':"1 1 1 1 1 0 1",'?':"01110 10001 00001 00110 00100 00000 00100",' ':"000 "*7}.items()}
def width(t,s=1): return sum((len(FONT[ch][0])+1)*s for ch in t)-s
class Cv:
    def __init__(s,im=None): s.im=im or Image.new("RGB",(W,H)); s.p=s.im.load()
    def px(s,x,y,col):
        x,y=int(x),int(y)
        if 0<=x<W and 0<=y<H: s.p[x,y]=col
    def rect(s,x,y,w,h,col):
        for j in range(h):
            for i in range(w): s.px(x+i,y+j,col)
    def spr(s,rows,x,y,pal,flip=False):
        for j,r in enumerate(rows):
            for i,ch in enumerate(r[::-1] if flip else r):
                if ch!='.': s.px(x+i,y+j,pal[ch])
    def text(s,t,x,y,col,sc=1,out=INK,shade=None):
        cells=[]
        for ch in t:
            g=FONT[ch]
            for j,r in enumerate(g):
                for i,b in enumerate(r):
                    if b=='1': cells+=[(x+i*sc+a,y+j*sc+b2,j*sc+b2) for a in range(sc) for b2 in range(sc)]
            x+=(len(g[0])+1)*sc
        if out:
            for (a,b,_) in cells:
                for d in ((-1,0),(1,0),(0,-1),(0,1),(1,1),(-1,-1),(1,-1),(-1,1)): s.px(a+d[0],b+d[1],out)
                if sc>1: s.px(a,b+2,out); s.px(a+1,b+2,out); s.px(a-1,b+2,out)
        for a,b,r in cells: s.px(a,b,shade(r) if shade else col)
# ---------------------------------------------------------------- scenery
R=random.Random(7); CX,CY,RI,RO=160,186,72,91; DECK=92; WATER=146
def hnoise(x,seed): 
    a=math.sin(x*.045+seed)*7+math.sin(x*.11+seed*2)*4+math.sin(x*.023+seed*3)*8
    return a
def backdrop():
    k=Cv()
    for y in range(H):
        for x in range(W):
            v=min(y/WATER,1)**1.15*(len(SKY)-1)
            d=math.hypot(x-CX,(y-126)*1.1); v+=max(0,1.6-d/60)
            i=int(v); f=v-i
            if f>(BAYER[y%4][x%4]+.5)/16: i+=1
            k.px(x,y,SKY[min(i,9)])
    for y in range(100,WATER):                                # sun, striped near the water
        for x in range(130,191):
            if math.hypot(x-CX,y-126)<=19 and not (y>128 and (y-128)%5 in (0,)): k.px(x,y,c("fff3c4") if y<126 else c("ffe08f"))
    for lay,(base,col,seed) in enumerate(((112,c("7c3a78"),1.3),(124,c("55296a"),4.1),(134,c("371e54"),2.2))):
        for x in range(W):
            open_=abs(x-CX)/160
            top=base-hnoise(x,seed)*(.45+open_)-open_*(20-lay*5)+max(0,1-open_*2.1)**1.5*(44-lay*9)
            for y in range(int(top),WATER):
                if y>=0: k.px(x,y,col)
    return k
def masonry(k):
    ST=[c("6f6a8e"),c("7d789b"),c("625d82"),c("8a85a6")]; JO=c("38325a"); HI=c("aaa6c4"); LO=c("4c466e")
    def brick(x,y,bw=13,bh=7):
        r=(y-DECK)//bh; o=(r%2)*(bw//2); b=(x+o)//bw
        if (y-DECK)%bh==0 or (x+o)%bw==0: return JO
        rr=random.Random(b*91+r*17); col=ST[rr.randrange(4)]
        if (y-DECK)%bh==1: col=HI if rr.random()<.6 else col
        if (y-DECK)%bh==bh-1: col=LO
        return col
    for y in range(DECK,H):
        for x in range(62,259):
            d=math.hypot(x+.5-CX,y+.5-CY)
            if d>=RO and y<WATER+6: k.px(x,y,brick(x,y))
            elif RI<=d<RO:
                a=math.degrees(math.atan2(x+.5-CX,CY-y)); step=13.2; n=math.floor((a+step/2)/step); fr=(a+step/2)/step-n
                rr=random.Random(n+50); col=[c("8f88ad"),c("a19abc"),c("817a9f")][rr.randrange(3)]
                if fr*step*d/57.3<1.1 or d>RO-1.2: col=JO
                elif d>RO-2.6: col=c("c4bfd8")
                elif d<RI+1.5: col=c("56507a")
                elif rr.random()<0 : pass
                k.px(x,y,col)
            # sunset light on the underside
            if RI<=d<RI+1 and abs(x-CX)<48: k.px(x,y,c("f38460"))
    G=random.Random(3)
    for _ in range(60):                                        # moss and chips
        x,y=G.randrange(64,256),G.randrange(DECK+4,WATER)
        if math.hypot(x-CX,y-CY)>RO+2: k.rect(x,y,G.randrange(1,3),1,G.choice([c("4f7a5b"),c("3d6250"),LO]))
def cliffs(k):
    ro=[c("3a2a4f"),c("46345c"),c("2d2042"),c("56406b")]
    for side in (0,1):
        for y in range(DECK-2,H):
            edge=66+math.sin(y*.35+side)*2+((y//9)%2)*3-(y-DECK)*.10
            for i in range(int(edge)):
                x=i if side==0 else W-1-i
                rr=random.Random((x//6)*31+(y//5)*7+side); col=ro[rr.randrange(3)]
                if edge-i<2: col=ro[3]
                if (y%5==0) and rr.random()<.7: col=ro[2]
                k.px(x,y,col)
        for i in range(64):                                    # grass
            x=i if side==0 else W-1-i; r=random.Random(i*5+side); h=r.randrange(1,4)
            for y in range(DECK-h+1,DECK+2+r.randrange(3)): k.px(x,y,[c("4f9a63"),c("3b7a58"),c("77c06f")][r.randrange(3)])
    for x,s in ((14,1),(33,0),(287,1),(306,0),(4,0)):         # pines
        h=26 if s else 18
        for j in range(h):
            w=int((j%7)*.9+j*.18)+1
            for i in range(-w,w+1): k.px(x+i,DECK-3-h+j,c("1d3b44") if i>0 else c("2a5550"))
        k.rect(x,DECK-3,2,4,c("2d2042"))
def deck(k):
    for x in range(56,265):
        k.px(x,DECK,c("d9d4e8")); k.px(x,DECK+1,c("a6a0c0")); k.px(x,DECK+2,c("5b5580")); k.px(x,DECK+3,INK)
KS={'red':("ff9a8a","e5484d","9c2440","ffd0c4"),'amber':("ffd98a","e39a3b","a2602f","fff3c4"),'ok':("b8fff0","35d6c0","1b8a92","ffffff")}
def keystone(k,state,t,dx=0,crack=False,glow=0):
    hi,mid,lo,wh=map(c,KS[state])
    for y in range(DECK+1,121):
        hw=17-(y-DECK)*.27
        for x in range(int(CX-hw),int(CX+hw)+1):
            e=min(x-(CX-hw),CX+hw-x)
            col=INK if e<1 or y in (DECK+1,120) else hi if (e<2.3 and x<CX) or y==DECK+2 else lo if (e<2.3) or y==119 else mid
            if col==mid and (x+y)%7==0 and (x*3+y)%5==0: col=lo
            k.px(x+dx,y,col)
    # emblem: an eye, because it has to be inspected
    eye=["...#####...","..#ooooo#..",".#oo###oo#.","#oo#####oo#",".#oo###oo#.","..#ooooo#..","...#####..."]
    k.spr(eye,CX-5+dx,DECK+7,{'#':INK,'o':wh})
    k.px(CX-1+dx,DECK+9,wh)
    if crack:
        for x,y in ((-9,3),(-8,4),(-8,5),(-7,6),(-6,7),(-7,8),(-7,16),(-6,17),(-5,18),(-4,18),(-3,19),(8,14),(7,15),(7,16),(6,17),(7,18),(6,19),(5,20)): k.px(CX+x+dx,DECK+y,INK)
    if glow:
        for i in range(16):
            a=i*math.pi/8+t*.05; r=21+glow*5
            for q in range(2):
                x,y=CX+math.cos(a)*(r+q*2),107+math.sin(a)*(r+q*2)*.85
                if y>DECK+4 : k.px(x,y,hi if q==0 else mid)
PAGE=["ooooooooo..","oWWWWWWWoo.","oRRRRRRWooo","oRRRRRRWWWo","oWWWWWWWWWo","oggggggggWo","oWWWWWWWWWo","ogggggggWWo","oWWWWWWWWWo","oggggggggWo","oWWWWWWWWWo","ogggggWWWWo","oWWWWWWWWWo","ooooooooooo"]
CHART=PAGE[:2]+["oWWWWWWWooo","oWWWWWWWWWo","oWWWWWWWRWo","oWWWWWWWRWo","oWWWWRWWRWo","oWWWWRWWRWo","oWWRWRWWRWo","oWWRWRWWRWo","oWWRWRWWRWo","ogggggggggo","oWWWWWWWWWo","ooooooooooo"]
BOOK=[".oooooooooo","oRRRRRRRRRo","oRrRRRRRRRo","oRrWWWWWWRo","oRrWWWWWWRo","oRrRRRRRRRo","oRrRRRRRRRo","oRrRRRRRRRo","oRrRRRRRRRo","oRrRRRRRRRo","oRRRRRRRRRo","oWWWWWWWWWo","oggggggggWo",".oooooooooo"]
DISK=["..ooooooo..",".oRRRRRRRo.","oRRRRRRRRRo","orRRRRRRRro","oRrrrrrrrRo","oRRRRRRRWRo","orRRRRRRRro","oRrrrrrrrRo","oRRRRRRRWRo","orRRRRRRRro","oRrrrrrrrRo","oRRRRRRRWRo",".oRRRRRRRo.","..ooooooo.."]
def pal(r,d): return {'o':INK,'W':c("fff6e0"),'g':c("b9a9b5"),'R':c(r),'r':c(d)}
PR=pal("e5484d","9c2440")
IND=[(BOOK,pal("4fbf6b","2c7a50"),62,(-20,30)),(DISK,pal("b77cff","7446b8"),258,(330,30))]
BOT=["......yy......",".......o......","...oooooooo...","..oLLLLLLLLo..",".oLoooooooooo.",".oLoKKKKKKKKo.",".oLoKKeKKeKKo.",".oLoKKeKKeKKo.",".oLoooooooooo.","..oLLLLLLLLo..","...oooooooo...",".ooOTTTTTTOo..","oBBoTTttTToLo.","oBBoTTttTToLo.",".ooooooooooo.."]
LEG=[["...oDo.oDo....","...oDo.oDo....","..oDDooDDo...."],["..oDo...oDo...",".oDo.....oDo..",".oDDo....oDDo."],["...oDo.oDo....","...oDo.oDo....","..oDDooDDo...."],["....oDoDo.....","....oDDo......","...oDDDDo....."]]
def robot(k,x,step,look,lamp):
    y=DECK-18+(1 if step in(1,3) else 0)
    p={'o':INK,'L':c("e9eef7"),'K':c("1c2747"),'e':c(look),'y':c(lamp),'T':c("ff9f43"),'t':c("ffe0a0"),'O':INK,'B':c("4a6fa5"),'D':c("8fa1bd")}
    k.spr(BOT,x,y,p); k.spr(LEG[step],x,DECK-3,p)
def bubble(k,t,x,y,bg,fg=INK):
    w=width(t)+7
    k.rect(x+1,y,w-2,13,INK); k.rect(x,y+1,w,11,INK); k.rect(x+1,y+1,w-2,11,c(bg)); k.rect(x+4,y+12,4,1,c(bg)); k.px(x+3,y+12,INK);k.px(x+8,y+12,INK)
    for j in range(3): k.px(x+4+j,y+13+j,INK) if 0 else None
    k.rect(x+4,y+13,3,1,c(bg)); k.px(x+3,y+13,INK); k.px(x+7,y+13,INK); k.rect(x+4,y+14,2,1,c(bg)); k.px(x+3,y+14,INK); k.px(x+6,y+14,INK); k.px(x+4,y+15,INK)
    k.text(t,x+4,y+3,fg,out=None)
def thread(k,x0,y0,x1,y1,col,t,dim):
    n=int(max(abs(x1-x0),abs(y1-y0)))
    for i in range(n):
        q=(i-t*2)%8
        k.px(x0+(x1-x0)*i/n,y0+(y1-y0)*i/n,col if q<3 else dim)
def ease(a): a=max(0,min(1,a)); return a*a*(3-2*a)
def title(k,t):
    s="KEYSTONE"; x=CX-width(s,3)//2; g=[c(a) for a in ("fffbe6","fff0b8","ffdf86","ffc861","ffab55","f9864f","e8605a")]
    k.text(s,x,9,None,3,shade=lambda r:g[min(r//3,6)])
base=backdrop(); STARS=[(R.randrange(W),R.randrange(0,58),R.random()*6.28) for _ in range(46)]
CL=[(20,52,34),(210,40,40),(120,66,26),(280,68,30)]
fg=Cv(Image.new("RGB",(W,H),(1,2,3))); cliffs(fg); masonry(fg); deck(fg); 
mask=Image.new("1",(W,H)); mp=mask.load()
for y in range(H):
    for x in range(W): mp[x,y]=fg.p[x,y]!=(1,2,3)
def frame(t,hero=False):
    k=Cv(base.im.copy())
    for x,y,ph in STARS:
        b=math.sin(ph+t*2*math.pi*3/N)
        k.px(x,y,c("fff3c4") if b>.3 else c("a99bd0") if b>-.5 else c("5a4a8a"))
    for x,y,w in CL:                                            # clouds, whole laps per loop
        x=(x+t*(W+60)/N/ (1) )%(W+60)-40 if 0 else x+4*math.sin(t*2*math.pi/N+x)
        for j,(a,b) in enumerate(((6,w-14),(2,w-6),(0,w))): k.rect(x+a,y+j*2,b,2,[c("a3508a"),c("86407f"),c("6c3578")][j])
    for y in range(WATER,H):                                    # river with the sun in it
        for x in range(W):
            i=(y-WATER)/14; w=7+i*20
            v=math.sin(x*.35+y*1.9+t*2*math.pi*4/N)+math.sin(x*.13-y*1.1-t*2*math.pi*2/N)
            col=c("4a2a6e") if v<.4 else c("71347c")
            if abs(x-CX)<w and v>-.5+abs(x-CX)/w: col=c("ffb066") if v<.9 else c("ffe08f")
            k.px(x,y,col)
    k.im.paste(fg.im,(0,0),mask); k.p=k.im.load()
    title(k,t)
    # ---- story: walk 0-20, look 20-30, collapse 30-46, warn 46-60, evidence 60-80, cross 80-108
    kx=CX; ky=DECK+2
    if hero: st='red'; walk=0
    col5=c("ff8d7a"); dim5=c("8a3550")
    def spot(i):
        if hero: a=0
        elif t<60: a=ease((t-30+abs(i-2)*2-4)/9) if t>=30 else 0
        else: a=1-ease((t-100)/8)                                # fans out again, so the loop closes
        x=84+i*38
        return x+(CX-x)*a, 52+round(1.5*math.sin(t*2*math.pi*3/N+i))*(1-a), a
    shown=[i for i in (0,4,1,3,2) if i==2 or spot(i)[2]<1]
    for i in shown:
        x,y,_=spot(i); thread(k,x,y+7,kx,ky,col5,t,dim5)
    for i in shown:
        x,y,_=spot(i); k.spr(PAGE,round(x)-5,round(y)-7,PR)
        if 20<=t<30 and (t//2)%5==i and not hero: k.rect(round(x)-7,round(y)+(t%2)*4-4,15,1,c("8ffcff"))
    if t>=60 and not hero:
        for n,(sp,p,x,src) in enumerate(IND):
            a=ease((t-62-n*7)/7); gone=ease((t-100)/6)
            if a<=0 or gone>=1: continue
            px=src[0]+(x-src[0])*a; py=src[1]+(52-src[1])*a+round(1.5*math.sin(t*2*math.pi*3/N+n*2))
            px+=(src[0]-px)*gone; py+=(src[1]-py)*gone
            if a>=1 and gone<=0: thread(k,px,py+7,kx,ky,p['R'],t,p['r'])
            k.spr(sp,round(px)-5,round(py)-7,p)
    # keystone
    if hero: keystone(k,'red',t,crack=True)
    elif t<42 or t>=104: keystone(k,'amber',t)
    elif t<60: keystone(k,'red',t,dx=(1 if t%2 else -1) if t<52 else 0,crack=True)
    elif t<76: keystone(k,'red' if t%4<2 and t<70 else 'amber',t,crack=t<70)
    else: keystone(k,'ok',t,glow=.5+.5*math.sin((t-76)*.7))
    if t<20: x=-16+round(ease(t/20)*0+t/20*112); step=(t//2)%4
    elif t<82: x,step=96,0
    else: x=96+round((t-82)/25*230); step=(t//2)%4
    look,lamp=("7dfcff","ffd98a") if t<44 or t>=104 else ("ff8d7a","e5484d") if t<60 else ("7dfcff","ffd98a") if t<76 else ("8dff9a","4fbf6b")
    robot(k,x,step,look if t%37 else "1c2747",lamp if (t//3)%2 else "fff6e0")
    # words
    if hero:
        a,b='5 CITATIONS','1 SOURCE!'; x0=CX-(width(a)+width(b)+9)//2
        k.text(a,x0,35,c('ffd98a')); k.text(b,x0+width(a)+9,35,c('ff8d7a')); bubble(k,'!',x+9,DECK-37,'ff8d7a'); return k.im
    if t<42: s,co=("5 CITATIONS","ffd98a")
    elif t<64: s,co="1 SOURCE!","ff8d7a"
    elif t<76: s,co=("1 SOURCE" if t<69 else "2 SOURCES"),"ffd98a"
    elif t<100: s,co="3 SOURCES","8dffb0"
    else: s,co="5 CITATIONS","ffd98a"
    if t<100: k.text(s,CX-width(s)//2,35,c(co))
    if 21<=t<32: bubble(k,"?",x+9,DECK-37,"fff6e0")
    if 45<=t<60: bubble(k,"!",x+9,DECK-37,"ff8d7a")
    if 60<=t<78: bubble(k,"VERIFY",x+7,DECK-37,"ffd98a")
    if 78<=t<90: bubble(k,"ACT!",min(x+9,280),DECK-37,"8dffb0")
    return k.im
if __name__=="__main__":
    fr=[frame(t) for t in range(N)]
    cols=set()
    for f in fr: cols|={q for _,q in f.getcolors(99999)}
    print("colours",len(cols))
    pl=Image.new("P",(1,1)); flat=[v for q in sorted(cols) for v in q][:768]; pl.putpalette(flat+[0]*(768-len(flat)))
    def out(name,sc):
        big=[f.quantize(palette=pl,dither=0).resize((W*sc,H*sc),0) for f in fr]
        big[0].save(name,save_all=True,append_images=big[1:],duration=[80]*N,loop=0,optimize=False,disposal=1)
    out("keystone-pixel.gif",3)
    frame(48,hero=True).resize((1280,640),0).save("keystone-pixel.png",optimize=True)
