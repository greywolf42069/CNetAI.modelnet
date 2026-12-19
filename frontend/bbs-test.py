import sys, os
from playwright.sync_api import sync_playwright
HERE=os.path.dirname(os.path.abspath(__file__))
URL='file://'+os.path.join(HERE,'index.html')+'?open=bbs'
res=[]
SIGNER_JS = '  /* ---------- crypto: keccak256 + secp256k1 ecrecover (zero-dep) ---------- */\n  var KECCAK_RC = [0x0000000000000001n,0x0000000000008082n,0x800000000000808an,0x8000000080008000n,0x000000000000808bn,0x0000000080000001n,0x8000000080008081n,0x8000000000008009n,0x000000000000008an,0x0000000000000088n,0x0000000080008009n,0x000000008000000an,0x000000008000808bn,0x800000000000008bn,0x8000000000008089n,0x8000000000008003n,0x8000000000008002n,0x8000000000000080n,0x000000000000800an,0x800000008000000an,0x8000000080008081n,0x8000000000008080n,0x0000000080000001n,0x8000000080008008n];\n  var KECCAK_R = [0,1,62,28,27,36,44,6,55,20,3,10,43,25,39,41,45,15,21,8,18,2,61,56,14];\n  var M64 = (1n << 64n) - 1n;\n  function rotl64(x, n) { n = BigInt(n); return n === 0n ? x : ((x << n) | (x >> (64n - n))) & M64; }\n  function keccak256(bytes) {\n    var rate = 136, st = new Array(25).fill(0n), i, x, y;\n    var padded = Array.from(bytes); padded.push(0x01);\n    while (padded.length % rate !== rate - 1) padded.push(0);\n    padded.push(0x80);\n    for (var off = 0; off < padded.length; off += rate) {\n      for (i = 0; i < rate; i++) st[(i / 8) | 0] ^= BigInt(padded[off + i]) << BigInt(8 * (i % 8));\n      for (var round = 0; round < 24; round++) {\n        var C = [], D = [];\n        for (x = 0; x < 5; x++) C[x] = st[x] ^ st[x + 5] ^ st[x + 10] ^ st[x + 15] ^ st[x + 20];\n        for (x = 0; x < 5; x++) D[x] = C[(x + 4) % 5] ^ rotl64(C[(x + 1) % 5], 1);\n        for (x = 0; x < 5; x++) for (y = 0; y < 5; y++) st[x + 5 * y] ^= D[x];\n        var B = new Array(25);\n        for (x = 0; x < 5; x++) for (y = 0; y < 5; y++)\n          B[y + 5 * ((2 * x + 3 * y) % 5)] = rotl64(st[x + 5 * y], KECCAK_R[x + 5 * y]);\n        for (x = 0; x < 5; x++) for (y = 0; y < 5; y++)\n          st[x + 5 * y] = B[x + 5 * y] ^ (~B[((x + 1) % 5) + 5 * y] & B[((x + 2) % 5) + 5 * y]) & M64;\n        st[0] ^= KECCAK_RC[round];\n      }\n    }\n    var out = [];\n    for (i = 0; i < 32; i++) out.push(Number((st[(i / 8) | 0] >> BigInt(8 * (i % 8))) & 0xffn));\n    return out;\n  }\n  var SECP_P = 0xfffffffffffffffffffffffffffffffffffffffffffffffffffffffefffffc2fn;\n  var SECP_N = 0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141n;\n  var SECP_G = [0x79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798n,\n                0x483ada7726a3c4655da4fbfc0e1108a8fd17b448a68554199c47d08ffb10d4b8n];\n  function modInv(a, m) { a = ((a % m) + m) % m; var e = m - 2n, r = 1n;\n    while (e) { if (e & 1n) r = r * a % m; a = a * a % m; e >>= 1n; } return r; }\n  function ecAdd(P, Q) { if (!P) return Q; if (!Q) return P;\n    var lam;\n    if (P[0] === Q[0]) { if ((P[1] + Q[1]) % SECP_P === 0n) return null;\n      lam = 3n * P[0] * P[0] % SECP_P * modInv(2n * P[1], SECP_P) % SECP_P; }\n    else lam = (Q[1] - P[1]) * modInv(Q[0] - P[0], SECP_P) % SECP_P;\n    var x = ((lam * lam - P[0] - Q[0]) % SECP_P + SECP_P) % SECP_P;\n    var y = ((lam * (P[0] - x) - P[1]) % SECP_P + SECP_P) % SECP_P;\n    return [x, y]; }\n  function ecMul(k, P) { var R = null; k = ((k % SECP_N) + SECP_N) % SECP_N;\n    while (k) { if (k & 1n) R = ecAdd(R, P); P = ecAdd(P, P); k >>= 1n; } return R; }\n  function bytesToHex(b) { return b.map(function (x) { return x.toString(16).padStart(2, "0"); }).join(""); }\n  function hexToBytes(h) { h = h.replace(/^0x/, ""); var o = [];\n    for (var i = 0; i < h.length; i += 2) o.push(parseInt(h.substr(i, 2), 16)); return o; }\n  function personalHash(msg) {\n    var mb = Array.from(new TextEncoder().encode(msg));\n    var pre = Array.from(new TextEncoder().encode("\\x19Ethereum Signed Message:\\n" + mb.length));\n    return keccak256(pre.concat(mb)); }\n  /* Recover signer address from personal_sign signature. Rejects malleable\n     high-s, bad v, out-of-range r/s. Returns lowercase 0x address or null. */\n  function recoverAddress(msg, sig) {\n    try {\n      var sb = hexToBytes(sig); if (sb.length !== 65) return null;\n      var r = BigInt("0x" + bytesToHex(sb.slice(0, 32)));\n      var s = BigInt("0x" + bytesToHex(sb.slice(32, 64)));\n      var v = sb[64]; if (v < 27) v += 27;\n      if (v !== 27 && v !== 28) return null;\n      if (r <= 0n || r >= SECP_N || s <= 0n || s > SECP_N / 2n) return null;\n      var x = r, alpha = (x * x % SECP_P * x + 7n) % SECP_P;\n      var beta = 1n, e = (SECP_P + 1n) / 4n, base = alpha;\n      while (e) { if (e & 1n) beta = beta * base % SECP_P; base = base * base % SECP_P; e >>= 1n; }\n      if (beta * beta % SECP_P !== alpha) return null;\n      var y = (beta & 1n) === BigInt(v - 27) ? beta : SECP_P - beta;\n      var R = [x, y];\n      var z = BigInt("0x" + bytesToHex(personalHash(msg)));\n      var rInv = modInv(r, SECP_N);\n      var Q = ecMul(rInv, ecAdd(ecMul(s, R), ecMul(SECP_N - (z % SECP_N), SECP_G)));\n      if (!Q) return null;\n      var pub = hexToBytes(Q[0].toString(16).padStart(64, "0") + Q[1].toString(16).padStart(64, "0"));\n      return "0x" + bytesToHex(keccak256(pub).slice(12));\n    } catch (err) { return null; }\n  }\n  window.__testBBS = { recoverAddress: recoverAddress,\n    keccak256Hex: function (s) { return bytesToHex(keccak256(Array.from(new TextEncoder().encode(s)))); } };\n\n\nwindow.__signKey1 = function(msg){\n  var d=1n,k=987654321n;\n  var R=ecMul(k,SECP_G), r=R[0]%SECP_N;\n  var z=BigInt("0x"+bytesToHex(personalHash(msg)));\n  var s=modInv(k,SECP_N)*(z+r*d)%SECP_N; var v=27+Number(R[1]&1n);\n  if(s>SECP_N/2n){s=SECP_N-s;v=v===27?28:27;}\n  return "0x"+r.toString(16).padStart(64,"0")+s.toString(16).padStart(64,"0")+v.toString(16).padStart(2,"0");\n};\nwindow.__mockChain = "0x1";\nwindow.ethereum = { request: function(a){\n  if(a.method==="eth_requestAccounts") return Promise.resolve(["0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf"]);\n  if(a.method==="eth_chainId") return Promise.resolve(window.__mockChain);\n  if(a.method==="wallet_switchEthereumChain") return Promise.reject(new Error("user rejected switch"));\n  if(a.method==="personal_sign"){\n    var hex=a.params[0].slice(2), bytes=[];\n    for(var i=0;i<hex.length;i+=2) bytes.push(parseInt(hex.substr(i,2),16));\n    return Promise.resolve(window.__signKey1(new TextDecoder().decode(new Uint8Array(bytes))));\n  }\n  if(a.method==="eth_call") return Promise.resolve("0x0");\n  return Promise.reject(new Error("unknown "+a.method));\n}};\n'
def check(n,c,d=''):
    res.append(c); print('PASS' if c else 'FAIL',n,d)
with sync_playwright() as pw:
    b=pw.chromium.launch()
    for label,w,h,touch in [('desktop',1280,800,False),('mobile',375,700,True)]:
        pg=b.new_page(viewport={'width':w,'height':h},has_touch=touch,is_mobile=touch)
        errs=[]; pg.on('pageerror',lambda e:errs.append(str(e)))
        pg.goto(URL); pg.wait_for_timeout(600)
        check(label+' icon', pg.is_visible('#icon-bbs'))
        pg.wait_for_timeout(300)
        check(label+' dial', 'ATDT' in pg.inner_text('#bbs-body'))
        pg.wait_for_timeout(3500)
        txt=pg.inner_text('#bbs-body')
        check(label+' boards', all(x in txt for x in ['/ann/','/gov/','/cit/','/wanted/','/cellar/','/random/']))
        check(label+' ann sysop-only label', 'SYSOP-ONLY' in txt and 'enforced on-chain' in txt)
        check(label+' ann no post buttons', pg.evaluate("document.querySelectorAll('[data-bbs-act=new]').length") == 0)
        check(label+' ann no reply/quote', pg.evaluate("document.querySelectorAll('[data-bbs-act=open],[data-bbs-act=quote]').length") == 0)
        check(label+' honest stage0', 'STAGE 0' in txt and 'never leave this device' in txt)
        check(label+' seed thread', 'FOUNDING DAY' in txt)
        pg.click('[data-bbs-board="gov"]'); pg.wait_for_timeout(300)
        check(label+' gov postbar visible', pg.is_visible('.bbs-postbar [data-bbs-act="new"]'))
        txt=pg.inner_text('#bbs-body')
        check(label+' gov no-voting copy', 'no on-chain voting' in txt and 'no reserve contract' in txt and '0%' in txt)
        pg.click('[data-bbs-act="catalog"]'); pg.wait_for_timeout(300)
        check(label+' catalog', pg.is_visible('.bbs-catalog'))
        pg.click('.bbs-cat'); pg.wait_for_timeout(300)
        check(label+' thread view', 'Return' in pg.inner_text('#bbs-body'))
        pg.click('[data-bbs-act="new"]'); pg.wait_for_timeout(300)
        pg.fill('#bbs-f-subj','test proposal')
        pg.fill('#bbs-f-body','hello citizens >greentext')
        pg.click('[data-bbs-act="submit"]'); pg.wait_for_timeout(400)
        txt=pg.inner_text('#bbs-body')
        check(label+' local post', 'hello citizens' in txt and 'LOCAL' in txt)
        pg.reload(); pg.wait_for_timeout(3900)
        pg.click('[data-bbs-board="gov"]'); pg.wait_for_timeout(300)
        check(label+' persists', 'test proposal' in pg.inner_text('#bbs-body'))
        pg.click('[data-bbs-act="ansi"]'); pg.wait_for_timeout(200)
        check(label+' ansi', pg.evaluate("document.querySelector('#win-bbs').classList.contains('ansi')"))
        pg.screenshot(path=os.path.join(HERE,f'shot-bbs-{label}.png'))
        check(label+' no pageerrors', not errs, ';'.join(errs[:2]))
        overflow=pg.evaluate("document.documentElement.scrollWidth>window.innerWidth+1")
        check(label+' no h-overflow', not overflow)
        pg.close()
    # ---- wallet sign-in (desktop only, mock key=1) ----
    pg=b.new_page(viewport={'width':1280,'height':800})
    errs=[]; pg.on('pageerror',lambda e:errs.append(str(e)))
    pg.add_init_script(SIGNER_JS)
    pg.goto(URL); pg.wait_for_timeout(600)
    vec=pg.evaluate("""()=>{const sig='0x08f4f37e2d8f74e18c1b8fde2374d5f28402fb8ab7fd1cc5b786aa40851a70cb5e659b93564e0118040f7bca6d477d8d6f393d3e6aae9c02d76f0f2579bb3dd41b';
      return [window.ModelNetBBS.recoverAddress('hello citizens',sig),
              window.ModelNetBBS.keccak256Hex('')];}""")
    check('recover vector', vec[0]=='0x7e5f4552091a69125d5dfcb7b8c2659029395bdf', str(vec))
    check('keccak vector', vec[1].startswith('c5d24601'))
    pg.wait_for_timeout(2800)
    check('signin button', pg.is_visible('[data-bbs-act="signin"]'))
    pg.click('[data-bbs-act="signin"]'); pg.wait_for_timeout(800)
    txt=pg.inner_text('#bbs-body')
    check('signed in chip', '0x7E5F' in txt or '0x7e5f' in txt.lower(), txt[:200])
    check('ann locked after signin (non-sysop)', 'SYSOP-ONLY' in txt and not pg.is_visible('#bbs-f-body'))
    check('ann no compose for signed non-sysop', pg.evaluate("document.querySelectorAll('[data-bbs-act=new]').length") == 0)
    pg.click('[data-bbs-board="gov"]'); pg.wait_for_timeout(300)
    check('tray session', '0x7E5F' in pg.inner_text('#bbs-tray') or '0x7e5f' in pg.inner_text('#bbs-tray').lower())
    ses=pg.evaluate("JSON.parse(localStorage.getItem('modelnet-bbs-session-v1')||'null')")
    check('session stored+nonce', bool(ses and 'Nonce:' in ses['msg'] and 'Chain ID: 1' in ses['msg']))
    # signed post
    pg.click('[data-bbs-act="new"]'); pg.wait_for_timeout(300)
    pg.fill('#bbs-f-subj','signed hello'); pg.fill('#bbs-f-body','from a citizen wallet')
    check('sign checkbox default on', pg.is_checked('#bbs-f-sign'))
    pg.click('[data-bbs-act="submit"]'); pg.wait_for_timeout(900)
    txt=pg.inner_text('#bbs-body')
    check('signed post badge', 'SIGNED' in txt and 'signed hello' in txt)
    env=pg.evaluate("""()=>{const d=JSON.parse(localStorage.getItem('modelnet-bbs-local-v1'));
      const t=(d.gov||[]).find(x=>x.subj==='signed hello'); return t&&t.envelope;}""")
    check('envelope stored', bool(env and env['address'].startswith('0x7e5f') and env['sig'] and env['bodyHash']))
    ok=pg.evaluate("""(env)=>window.ModelNetBBS.recoverAddress(env.msg,env.sig)===env.address""", env)
    check('envelope verifies', ok)
    # malleable high-s rejected
    mal=pg.evaluate("""(env)=>{const n=BigInt('0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141');
      const s=BigInt('0x'+env.sig.slice(66,130)); const s2=(n-s).toString(16).padStart(64,'0');
      const v=env.sig.slice(130)==='1b'?'1c':'1b';
      return window.ModelNetBBS.recoverAddress(env.msg, env.sig.slice(0,66)+s2+v);}""", env)
    check('malleable rejected', mal is None, str(mal))
    # sign out
    pg.click('[data-bbs-act="signout"]'); pg.wait_for_timeout(300)
    check('signed out', pg.is_visible('[data-bbs-act="signin"]'))
    check('session cleared', pg.evaluate("localStorage.getItem('modelnet-bbs-session-v1')") is None)
    # wrong chain
    pg.evaluate("window.__mockChain='0x89'")
    pg.click('[data-bbs-act="signin"]'); pg.wait_for_timeout(700)
    check('wrong chain dlg', 'Wrong network' in pg.inner_text('#win-dialog'))
    pg.click('#dlg-btns button'); pg.wait_for_timeout(200)
    check('wrong chain no session', pg.evaluate("localStorage.getItem('modelnet-bbs-session-v1')") is None)
    check('wallet no pageerrors', not errs, ';'.join(errs[:2]))
    pg.screenshot(path=os.path.join(HERE,'shot-bbs-signedin.png'))
    pg.close()


    # ---- round 2 adversarial ----
    pg=b.new_page(viewport={'width':375,'height':700},has_touch=True,is_mobile=True)
    errs=[]; pg.on('pageerror',lambda e:errs.append(str(e)))
    pg.add_init_script(SIGNER_JS)
    pg.goto(URL); pg.wait_for_timeout(600)
    # crafted hostile localStorage: XSS img, fake envelope, oversized body
    pg.evaluate("""()=>{
      const evil={ann:[{no:900001,name:'<img src=x onerror=window.__xss=1>',subj:'<script>window.__xss=2</'+'script>',
        body:'<svg onload=window.__xss=3>\\n>greentext <b>bold</b>\\n>>1071',
        img:'x" onerror="window.__xss=4',ts:Date.now(),local:true,replies:[],
        signed:true,envelope:{address:'0x7e5f4552091a69125d5dfcb7b8c2659029395bdf',
          msg:'fake',sig:'0x'+'11'.repeat(65),bodyHash:'0x00'}}],
        _nextNo:900002};
      localStorage.setItem('modelnet-bbs-local-v1',JSON.stringify(evil));
      localStorage.setItem('modelnet-bbs-session-v1',JSON.stringify(
        {address:'0x7e5f4552091a69125d5dfcb7b8c2659029395bdf',msg:'forged',sig:'0x'+'22'.repeat(65),
         exp:Date.now()+999999,chainId:1}));
    }""")
    pg.reload(); pg.wait_for_timeout(3400)
    check('xss not executed', pg.evaluate("window.__xss===undefined"))
    txt=pg.inner_text('#bbs-body')
    check('local ann post hidden (sysop-only)', 'greentext' not in txt and 'SYSOP-ONLY' in txt)
    pg.click('[data-bbs-board="random"]'); pg.wait_for_timeout(300)
    check('fake envelope stripped', 'SIGNED' not in txt)
    check('forged session rejected', pg.is_visible('[data-bbs-act="signin"]'))
    # compose XSS + long post
    pg.click('[data-bbs-act="new"]'); pg.wait_for_timeout(300)
    pg.fill('#bbs-f-name','"><svg onload=window.__xss=9>')
    pg.fill('#bbs-f-subj','xss test')
    pg.fill('#bbs-f-body','<img src=x onerror=window.__xss=10>\n>'+'A'*5000)
    pg.click('[data-bbs-act="submit"]'); pg.wait_for_timeout(600)
    check('compose xss inert', pg.evaluate("window.__xss===undefined"))
    body_len=pg.evaluate("""()=>{const d=JSON.parse(localStorage.getItem('modelnet-bbs-local-v1'));
      const t=(d.random||[]).find(x=>x.subj==='xss test'); return t?t.body.length:-1;}""")
    check('long post capped 4000', 0 < body_len <= 4000, str(body_len))
    # quota: fill localStorage then post
    pg.evaluate("""()=>{let i=0;for(const n of [100000,10000,1000,100,10]){try{while(true)localStorage.setItem('fill'+(i++),'x'.repeat(n));}catch(e){}}}""")
    pg.click('[data-bbs-act="new"]'); pg.wait_for_timeout(300)
    pg.fill('#bbs-f-subj','quota'); pg.fill('#bbs-f-body','should not save')
    pg.click('[data-bbs-act="submit"]'); pg.wait_for_timeout(600)
    check('quota dlg shown', 'storage is full' in pg.inner_text('#win-dialog').lower())
    pg.click('#dlg-btns button'); pg.wait_for_timeout(200)
    pg.evaluate("Object.keys(localStorage).filter(k=>k.startsWith('fill')).forEach(k=>localStorage.removeItem(k))")
    # wallet rejection path
    pg.evaluate("""()=>{window.ethereum.request=(a)=>Promise.reject(Object.assign(new Error('rejected'),{code:4001}));}""")
    pg.click('[data-bbs-act="signin"]'); pg.wait_for_timeout(600)
    check('wallet rejection dlg', 'rejected' in pg.inner_text('#win-dialog').lower())
    pg.click('#dlg-btns button'); pg.wait_for_timeout(200)
    check('adversarial no pageerrors', not errs, ';'.join(errs[:2]))
    check('adversarial no h-overflow', not pg.evaluate("document.documentElement.scrollWidth>window.innerWidth+1"))
    pg.screenshot(path=os.path.join(HERE,'shot-bbs-adversarial.png'))
    pg.close()
    b.close()

print(f"{sum(res)}/{len(res)}")
sys.exit(0 if all(res) else 1)
