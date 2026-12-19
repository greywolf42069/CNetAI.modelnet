"""ModelNet95 launched-state dry-run — dummy config + mock wallet + mock RPC.

Real headless Chromium, 375px touch, computed-visibility assertions.
No mainnet, no spend: every address/hash below is constructed dummy data,
the wallet is a JS mock, RPC is a localhost stub. Config is served with
launched:true + dummy contract addresses via route-level override of the
real config.js (the committed config.js stays pre-launch).

Run: ~/workspace/tools/pw-venv/bin/python launch-test.py
"""
import json, os, re, sys, threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
results = []
def check(name, cond, detail=''):
    results.append((name, bool(cond), detail))
    print(('PASS' if cond else 'FAIL'), name, detail)

# ---- dummy identities (constructed, never literals) ----
def dummy(byte): return '0x' + byte * 20
ADDR = {'MNST': dummy('11'), 'VRGDA_AUCTION': dummy('22'), 'SPONSOR_VAULT': dummy('33'),
        'FEE_SPLITTER': dummy('44'), 'AMM': dummy('55'),
        'SEAT_STAKING': dummy('77'), 'FOUNDER_VESTING': dummy('88'), 'LIQUIDITY_SEEDER': dummy('99')}
ACCOUNT = dummy('aa')
TXHASH = '0x' + 'cd' * 32

# ---- mock RPC state (mutated by scenarios) ----
RPC = {'sim_revert': False, 'allowance': 0, 'rpc2_quote_mult': None, 'rpc1_error': False}
def word(v): return format(v, '064x')
def err_string(reason):
    b = reason.encode()
    return '0x08c379a0' + word(32) + word(len(b)) + b.hex().ljust(((len(b) + 31) // 32) * 64, '0')

def rpc_eth_call(data):
    sel, args = data[:10], data[10:]
    if RPC['sim_revert'] and sel in ('0x40993b26','0x5b480bac','0x8e19899e','0xa694fc3a','0x2e17de78','0x095ea7b3'):
        return {'error': {'code': 3, 'message': 'execution reverted: cost>maxCost',
                          'data': err_string('cost>maxCost')}}
    views = {'0x02c7e7af': 12 * 10**18, '0x55234ec0': 730 * 10**18,
             '0x398482d8': 222 * 10**15, '0x70a08231': 5 * 10**18,
             '0x98807d84': 2 * 10**18,
             '0xdd62ed3e': RPC['allowance']}
    if sel == '0xed1bd76c':  # quote(qty) = qty * 0.222 ETH
        return {'result': '0x' + word(int(args[:64], 16) * 222 // 1000)}
    if sel in views:
        return {'result': '0x' + word(views[sel])}
    if sel == '0x095ea7b3':  # approve simulation returns bool true
        return {'result': '0x' + word(1)}
    return {'result': '0x'}  # simulations of sends succeed

CONFIG_JS = [None]  # served override; None = real file
BOARD_JSON = [None]  # indexer board override
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        out = {'jsonrpc': '2.0', 'id': body.get('id', 1)}
        path = self.path.split('?')[0]
        if path == '/rpc' and RPC['rpc1_error']:
            out['error'] = {'code': -32000, 'message': 'endpoint one is lying/down'}
        elif body['method'] == 'eth_call':
            data = body['params'][0]['data']
            if path == '/rpc2' and RPC['rpc2_quote_mult'] is not None and data[:10] == '0xed1bd76c':
                qty = int(data[10:74], 16)
                out['result'] = '0x' + word(qty * RPC['rpc2_quote_mult'] // 1000)
            else:
                out.update(rpc_eth_call(data))
        elif body['method'] == 'eth_getCode':
            out['result'] = '0x60016000'  # dummy deployed code
        elif body['method'] == 'eth_blockNumber':
            out['result'] = '0x65'  # head 101, receipt block 100 -> 1 conf
        else:
            out['result'] = None
        payload = json.dumps(out).encode()
        self.send_response(200); self.send_header('content-type', 'application/json')
        self.send_header('content-length', str(len(payload))); self.end_headers()
        self.wfile.write(payload)
    def do_GET(self):
        path = self.path.split('?')[0].lstrip('/') or 'index.html'
        if path == 'leaderboard.json' and BOARD_JSON[0] is not None:
            payload = BOARD_JSON[0].encode(); ctype = 'application/json'
        elif path == 'config.js' and CONFIG_JS[0] is not None:
            payload = CONFIG_JS[0].encode(); ctype = 'text/javascript'
        else:
            full = os.path.join(HERE, path)
            if not os.path.isfile(full):
                self.send_response(404); self.end_headers(); return
            payload = open(full, 'rb').read()
            ctype = {'html':'text/html','js':'text/javascript','css':'text/css',
                     'webmanifest':'application/manifest+json','png':'image/png'}.get(
                     path.rsplit('.',1)[-1], 'application/octet-stream')
        self.send_response(200); self.send_header('content-type', ctype)
        self.send_header('cache-control', 'no-store')
        self.send_header('content-length', str(len(payload))); self.end_headers()
        self.wfile.write(payload)

server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
PORT = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{PORT}/'

def live_config(launch_iso=None, rpc=None):
    cfg = open(os.path.join(HERE, 'config.js')).read()
    cfg = cfg.replace('launched: false', 'launched: true')
    launch_iso = launch_iso or (datetime.now(timezone.utc) - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
    cfg = re.sub(r'launchTimestampUtc: "[^"]+"', f'launchTimestampUtc: "{launch_iso}"', cfg)
    for k, v in ADDR.items():
        cfg = re.sub(rf'({k}:\s*)"0x0+"', rf'\g<1>"{v}"', cfg)
    rpc = rpc or f'http://127.0.0.1:{PORT}/rpc'
    eps = rpc if isinstance(rpc, list) else [rpc]
    cfg = re.sub(r'rpcEndpoints: \[[^\]]+\]',
                 'rpcEndpoints: [' + ', '.join(f'"{e}"' for e in eps) + ']', cfg)
    assert 'launched: true' in cfg and ADDR['VRGDA_AUCTION'] in cfg
    return cfg

MOCK_WALLET = """
window.__mock = {chain:'0x1', mode:'ok', receipt:'0x1', receiptNulls:0, ethCallFails:false, account:'%s', handlers:{}};
window.__txs = [];
window.__mock.emit = (ev, arg) => { (window.__mock.handlers[ev] || []).forEach(fn => fn(arg)); };
window.ethereum = {
  on: (ev, fn) => { (window.__mock.handlers[ev] = window.__mock.handlers[ev] || []).push(fn); },
  removeListener: (ev, fn) => { window.__mock.handlers[ev] = (window.__mock.handlers[ev] || []).filter(f => f !== fn); },
  request: async ({method, params}) => {
    const m = window.__mock;
    if (method === 'eth_requestAccounts') {
      if (m.mode === 'rejectConnect') throw {code:4001, message:'User rejected the request.'};
      return [m.account];
    }
    if (method === 'eth_accounts') return [m.account];
    if (method === 'eth_chainId') return m.chain;
    if (method === 'eth_blockNumber') return '0x65';
    if (method === 'wallet_switchEthereumChain') {
      if (m.mode === 'rejectSwitch') throw {code:4001, message:'User rejected the request.'};
      m.chain = params[0].chainId; return null;
    }
    if (method === 'eth_sendTransaction') {
      if (m.mode === 'rejectTx') throw {code:4001, message:'User rejected the request.'};
      if (m.mode === 'insufficient') throw {code:-32000, message:'insufficient funds for gas * price + value'};
      window.__txs.push(params[0]); return '%s';
    }
    if (method === 'eth_getTransactionReceipt') {
      if (m.receiptNulls > 0) { m.receiptNulls--; return null; }
      return {status: m.receipt, transactionHash: params[0], blockNumber: '0x64'};
    }
    if (method === 'eth_call') {
      if (m.ethCallFails) throw new Error('network down');
      return '0x';
    }
    throw new Error('unmocked ' + method);
  }
};
""" % (ACCOUNT, TXHASH)

def new_page(browser, wallet=True):
    ctx = browser.new_context(viewport={'width':375,'height':700}, has_touch=True, is_mobile=True)
    pg = ctx.new_page()
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg._errs = errs
    if wallet: pg.add_init_script(MOCK_WALLET)
    pg.goto(BASE); pg.wait_for_timeout(700)
    # The terminal opens FOUNDING.TXT at boot on top of the desktop.
    # Close it with a real tap so desktop icons are reachable.
    if pg.locator('#win-manifesto .tb-close').is_visible():
        pg.tap('#win-manifesto .tb-close'); pg.wait_for_timeout(120)
    return ctx, pg

def vis(pg, sel):
    return pg.evaluate(f"(()=>{{const e=document.querySelector('{sel}');"
                       f"return e?getComputedStyle(e).display!=='none':false}})()")
def text(pg, sel):
    return pg.evaluate(f"document.querySelector('{sel}')?.textContent||''")
def dlg_title(pg): return text(pg, '#dlg-title')
def dlg_msg(pg): return text(pg, '#dlg-msg')
def wait_dlg(pg, title_part, timeout=8000):
    pg.wait_for_function(
        f"document.querySelector('#dlg-title')?.textContent.includes({json.dumps(title_part)})"
        f" && getComputedStyle(document.querySelector('#win-dialog')).display!=='none'",
        timeout=timeout)
def tap_dlg(pg, label):
    pg.locator('#dlg-btns button', has_text=label).first.tap(); pg.wait_for_timeout(350)
def open_win(pg, wid):
    pg.tap(f'.desktop-icon[data-open="{wid}"]'); pg.wait_for_timeout(350)
def connect(pg):
    pg.tap('#connect-btn'); pg.wait_for_timeout(500)

with sync_playwright() as p:
    b = p.chromium.launch()

    # ---------- countdown -> live transition, no reload ----------
    launch = (datetime.now(timezone.utc) + timedelta(seconds=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
    CONFIG_JS[0] = live_config(launch_iso=launch)
    ctx, pg = new_page(b)
    open_win(pg, 'win-auction')
    check('transition: pre-genesis banner', 'PRE-LAUNCH' in text(pg, '#auc-banner'), text(pg, '#auc-banner'))
    pg.evaluate("window.__noReload = 42")
    pg.wait_for_function("document.querySelector('#auc-banner').textContent.includes('LIVE')", timeout=12000)
    check('transition: banner flips LIVE without reload',
          pg.evaluate("window.__noReload") == 42 and vis(pg, '#auc-banner'))
    check('transition: countdown shows LIVE', text(pg, '#countdown') == 'LIVE', text(pg, '#countdown'))
    pg.wait_for_function("document.querySelector('#auc-status').textContent==='LIVE'", timeout=8000)
    check('transition: auction status LIVE + sold from chain', '12 / 742' in text(pg, '#auc-sold'), text(pg, '#auc-sold'))
    pg.screenshot(path=os.path.join(HERE, 'shot-live-auction.png'))
    ctx.close()

    # ---------- buy: connect/quote/confirm/pending/success ----------
    CONFIG_JS[0] = live_config(); RPC.update(sim_revert=False, allowance=0)
    ctx, pg = new_page(b)
    open_win(pg, 'win-auction')
    pg.tap('#auc-buy-btn'); pg.wait_for_timeout(400)
    check('buy: not-connected dialog', dlg_title(pg) == 'Wallet not connected' and vis(pg, '#win-dialog'), dlg_title(pg))
    tap_dlg(pg, 'Connect now'); pg.wait_for_timeout(400)
    check('buy: Connect now connects', text(pg, '#connect-btn') == 'Connected', text(pg, '#connect-btn'))
    pg.fill('#auc-qty', '2'); pg.wait_for_timeout(200)
    pg.evaluate("window.__mock.receiptNulls = 1")
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?')
    msg = dlg_msg(pg)
    check('buy: confirm shows live quote + cap + config address',
          '0.444 ETH' in msg and '0.45288 ETH' in msg and ADDR['VRGDA_AUCTION'] in msg, msg.replace('\n',' | ')[:160])
    pg.screenshot(path=os.path.join(HERE, 'shot-live-confirm.png'))
    tap_dlg(pg, 'Confirm in wallet'); wait_dlg(pg, 'Transaction pending')
    check('buy: pending dialog visible', vis(pg, '#win-dialog') and TXHASH in dlg_msg(pg))
    pg.screenshot(path=os.path.join(HERE, 'shot-live-pending.png'))
    wait_dlg(pg, 'Success', timeout=10000)
    check('buy: success dialog', '2 MNST' in dlg_msg(pg), dlg_msg(pg).replace('\n',' | '))
    pg.screenshot(path=os.path.join(HERE, 'shot-live-success.png'))
    tx = pg.evaluate("window.__txs[0]")
    check('buy: tx to config auction, selector+qty, value=maxCost',
          tx['to'] == ADDR['VRGDA_AUCTION'] and tx['data'].startswith('0x40993b26')
          and int(tx['data'][10:74], 16) == 2 * 10**18
          and int(tx['value'], 16) == 444 * 10**15 * 102 // 100
          and tx.get('chainId') == '0x1', json.dumps(tx)[:160])
    tap_dlg(pg, 'OK')
    # cancel path
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?'); tap_dlg(pg, 'Cancel')
    check('buy: cancel sends nothing', pg.evaluate("window.__txs.length") == 1 and not vis(pg, '#win-dialog'))
    # rejected in wallet
    pg.evaluate("window.__mock.mode='rejectTx'")
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?'); tap_dlg(pg, 'Confirm in wallet')
    wait_dlg(pg, 'Rejected in wallet')
    check('buy: rejected-tx dialog', 'Nothing was sent' in dlg_msg(pg))
    pg.screenshot(path=os.path.join(HERE, 'shot-err-rejected.png'))
    tap_dlg(pg, 'OK'); pg.evaluate("window.__mock.mode='ok'")
    # insufficient funds
    pg.evaluate("window.__mock.mode='insufficient'")
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?'); tap_dlg(pg, 'Confirm in wallet')
    wait_dlg(pg, 'Not enough ETH')
    check('buy: insufficient-funds dialog', vis(pg, '#win-dialog'))
    tap_dlg(pg, 'OK'); pg.evaluate("window.__mock.mode='ok'")
    # receipt reverted
    pg.evaluate("window.__mock.receipt='0x0'")
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?'); tap_dlg(pg, 'Confirm in wallet')
    wait_dlg(pg, 'Transaction reverted', timeout=10000)
    check('buy: reverted-receipt dialog', 'gas fee is spent' in dlg_msg(pg))
    tap_dlg(pg, 'OK'); pg.evaluate("window.__mock.receipt='0x1'")
    check('buy page: no JS errors', not pg._errs, '; '.join(pg._errs[:2]))
    ctx.close()

    # ---------- simulation revert (before wallet) ----------
    RPC['sim_revert'] = True
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-auction')
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'This would fail on-chain')
    check('revert: simulation dialog with reason, no wallet tx',
          'cost>maxCost' in dlg_msg(pg) and pg.evaluate("window.__txs.length") == 0, dlg_msg(pg).replace('\n',' | '))
    pg.screenshot(path=os.path.join(HERE, 'shot-err-revert.png'))
    ctx.close(); RPC['sim_revert'] = False

    # ---------- wrong network + switch ----------
    ctx, pg = new_page(b)
    pg.evaluate("window.__mock.chain='0x89'")
    connect(pg); wait_dlg(pg, 'Wrong network')
    check('wrong network: dialog on connect', 'chain 137' in dlg_msg(pg) and 'Ethereum Mainnet' in dlg_msg(pg))
    pg.screenshot(path=os.path.join(HERE, 'shot-err-wrong-network.png'))
    tap_dlg(pg, 'Switch network'); wait_dlg(pg, 'Network switched')
    check('wrong network: one-tap switch works', pg.evaluate("window.__mock.chain") == '0x1')
    tap_dlg(pg, 'OK')
    pg.evaluate("window.__mock.emit('chainChanged','0x89')"); pg.wait_for_timeout(300)
    open_win(pg, 'win-auction'); pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Wrong network')
    check('wrong network: buy blocked pre-send', pg.evaluate("window.__txs.length") == 0)
    pg.evaluate("window.__mock.mode='rejectSwitch'")
    tap_dlg(pg, 'Switch network'); wait_dlg(pg, 'Switch failed')
    check('wrong network: rejected switch dialog', 'rejected the network switch' in dlg_msg(pg))
    ctx.close()

    # ---------- no wallet ----------
    ctx, pg = new_page(b, wallet=False)
    open_win(pg, 'win-auction'); pg.tap('#auc-buy-btn'); wait_dlg(pg, 'No wallet detected')
    check('no wallet: buy dialog plain language', 'nothing can be signed' in dlg_msg(pg))
    pg.screenshot(path=os.path.join(HERE, 'shot-err-no-wallet.png'))
    tap_dlg(pg, 'OK'); pg.tap('#connect-btn'); pg.wait_for_timeout(400)
    check('no wallet: connect dialog', dlg_title(pg) == 'No wallet detected')
    ctx.close()

    # ---------- RPC down ----------
    CONFIG_JS[0] = live_config(rpc='http://127.0.0.1:9/rpc')
    ctx, pg = new_page(b)
    pg.evaluate("window.__mock.ethCallFails = true")
    pg.wait_for_timeout(1500)
    check('rpc down: status bar says so', 'RPC DOWN' in text(pg, '#auc-status'), text(pg, '#auc-status'))
    connect(pg); open_win(pg, 'win-auction')
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Network unreachable')
    check('rpc down: buy dialog, nothing sent',
          'nothing was sent' in dlg_msg(pg) and pg.evaluate("window.__txs.length") == 0)
    pg.screenshot(path=os.path.join(HERE, 'shot-err-rpc-down.png'))
    ctx.close(); CONFIG_JS[0] = live_config()

    # ---------- sponsor / withdraw ----------
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-leaderboard')
    check('sponsor: live banner', 'LIVE' in text(pg, '#lb-banner'), text(pg, '#lb-banner'))
    pg.evaluate("document.querySelector('#sp-btn').scrollIntoView()")
    pg.tap('#sp-btn'); pg.wait_for_timeout(400)
    check('sponsor: empty id validation', dlg_title(pg) == 'Which artifact?', dlg_title(pg))
    tap_dlg(pg, 'OK')
    pg.fill('#sp-id', 'penclaw-test'); pg.fill('#sp-eth', '0.001')
    pg.tap('#sp-btn'); pg.wait_for_timeout(400)
    check('sponsor: below-minimum validation', dlg_title(pg) == 'Below minimum', dlg_msg(pg))
    tap_dlg(pg, 'OK')
    pg.fill('#sp-eth', '0.1'); pg.fill('#sp-uri', 'ipfs://example')
    pg.tap('#sp-btn'); wait_dlg(pg, 'Sponsor artifact?')
    msg = dlg_msg(pg)
    check('sponsor: confirm fee/net/lock/re-lock/hash disclosure',
          '0.003 ETH' in msg and '0.097 ETH' in msg and '111 days' in msg
          and 're-locks your WHOLE position' in msg and 'hashed from "penclaw-test"' in msg
          and ADDR['SPONSOR_VAULT'] in msg, msg.replace('\n',' | ')[:200])
    pg.screenshot(path=os.path.join(HERE, 'shot-live-sponsor.png'))
    tap_dlg(pg, 'Confirm in wallet'); wait_dlg(pg, 'Success', timeout=10000)
    tx = pg.evaluate("window.__txs[0]")
    check('sponsor: tx to config vault, value, selector+offset+uri',
          tx['to'] == ADDR['SPONSOR_VAULT'] and int(tx['value'], 16) == 10**17
          and tx['data'].startswith('0x5b480bac') and int(tx['data'][74:138], 16) == 64
          and bytes.fromhex(tx['data'][202:202+28]).decode() == 'ipfs://example', json.dumps(tx)[:160])
    tap_dlg(pg, 'OK')
    pg.evaluate("document.querySelector('#sp-withdraw-btn').scrollIntoView()")
    pg.tap('#sp-withdraw-btn'); wait_dlg(pg, 'Withdraw sponsorship?')
    tap_dlg(pg, 'Confirm in wallet'); wait_dlg(pg, 'Success', timeout=10000)
    tx = pg.evaluate("window.__txs[1]")
    check('withdraw: tx selector+same artifact id',
          tx['data'].startswith('0x8e19899e') and tx['data'][10:] == pg.evaluate("window.__txs[0].data.slice(10,74)"))
    ctx.close()

    # ---------- stake (exact approval) / unstake ----------
    RPC['allowance'] = 0
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-treasury')
    pg.wait_for_function("document.querySelector('#stk-balance').textContent.includes('5 MNST')", timeout=8000)
    check('stake: balances from chain',
          text(pg, '#stk-staked') == '2 MNST' and pg.locator('#stk-claim-btn').count() == 0
          and pg.locator('#stk-earned').count() == 0,
          text(pg, '#stk-staked'))
    pg.evaluate("document.querySelector('#stk-stake-btn').scrollIntoView()")
    pg.screenshot(path=os.path.join(HERE, 'shot-live-stake.png'))
    pg.fill('#stk-amt', '0.05'); pg.tap('#stk-stake-btn'); pg.wait_for_timeout(400)
    check('stake: below-minimum validation', dlg_title(pg) == 'Below minimum stake', dlg_title(pg))
    tap_dlg(pg, 'OK')
    pg.fill('#stk-amt', '1.5'); pg.tap('#stk-stake-btn'); wait_dlg(pg, 'Approve exact amount?')
    msg = dlg_msg(pg)
    check('stake: exact-approval disclosure',
          'exactly 1.5 MNST' in msg and 'Not unlimited' in msg and ADDR['SEAT_STAKING'] in msg and ADDR['MNST'] in msg,
          msg.replace('\n',' | ')[:160])
    tap_dlg(pg, 'Confirm in wallet'); wait_dlg(pg, 'Success', timeout=10000)
    tx = pg.evaluate("window.__txs[0]")
    check('stake: approve tx exact amount to staking spender',
          tx['to'] == ADDR['MNST'] and tx['data'].startswith('0x095ea7b3')
          and ADDR['SEAT_STAKING'][2:] in tx['data'] and int(tx['data'][74:138], 16) == 15 * 10**17)
    tap_dlg(pg, 'OK')
    RPC['allowance'] = 10**19
    pg.tap('#stk-stake-btn'); wait_dlg(pg, 'Stake seats?')
    tap_dlg(pg, 'Confirm in wallet'); wait_dlg(pg, 'Success', timeout=10000)
    tx = pg.evaluate("window.__txs[1]")
    check('stake: stake tx after approval', tx['to'] == ADDR['SEAT_STAKING']
          and tx['data'].startswith('0xa694fc3a') and int(tx['data'][10:74], 16) == 15 * 10**17)
    tap_dlg(pg, 'OK')
    pg.fill('#stk-amt', '0.5'); pg.tap('#stk-unstake-btn'); wait_dlg(pg, 'Unstake seats?')
    tap_dlg(pg, 'Confirm in wallet'); wait_dlg(pg, 'Success', timeout=10000)
    check('unstake: tx selector+amount', pg.evaluate("window.__txs[2].data").startswith('0x2e17de78'))
    check('stake page: no JS errors', not pg._errs, '; '.join(pg._errs[:2]))
    ctx.close()

    # ---------- hardening: TOCTOU / quorum / URI / fractional / board ----------
    CONFIG_JS[0] = live_config(); RPC.update(sim_revert=False, allowance=0,
                                             rpc2_quote_mult=None, rpc1_error=False)
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-auction')
    # fractional quote panel (F8)
    pg.fill('#auc-qty', '0.5'); pg.wait_for_timeout(250)
    check('hardening: fractional quote renders', 'ETH' in text(pg, '#auc-quote'),
          text(pg, '#auc-quote'))
    # TOCTOU: account switches between confirm and send -> abort, no tx
    pg.fill('#auc-qty', '1')
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?')
    pg.evaluate("window.__mock.account = '0x' + 'bb'.repeat(20)")
    tap_dlg(pg, 'Confirm in wallet'); wait_dlg(pg, 'changed — nothing sent')
    check('hardening: TOCTOU account switch aborts send',
          pg.evaluate("window.__txs.length") == 0, dlg_msg(pg).replace('\n', ' | ')[:140])
    tap_dlg(pg, 'OK')
    pg.evaluate("window.__mock.account = '%s'" % ACCOUNT)
    # double-tap mutex: second buy while confirm open cannot stack a flow
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?')
    pg.evaluate("document.querySelector('#auc-buy-btn').click()"); pg.wait_for_timeout(400)
    check('hardening: double-tap does not stack flows',
          pg.evaluate("window.__txs.length") == 0)
    tap_dlg(pg, 'Cancel'); pg.wait_for_timeout(200)
    check('hardening: cancel frees mutex, nothing sent',
          pg.evaluate("window.__txs.length") == 0 and not vis(pg, '#win-dialog'))
    ctx.close()

    # quorum disagreement on quote (2 endpoints, different answers) -> abort
    CONFIG_JS[0] = live_config(rpc=[f'http://127.0.0.1:{PORT}/rpc',
                                    f'http://127.0.0.1:{PORT}/rpc2'])
    RPC['rpc2_quote_mult'] = 999
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-auction')
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'disagree')
    check('hardening: quorum disagreement aborts before wallet',
          pg.evaluate("window.__txs.length") == 0, dlg_title(pg))
    tap_dlg(pg, 'OK'); ctx.close(); RPC['rpc2_quote_mult'] = None

    # JSON-RPC error on endpoint 1 retries endpoint 2 (reads + quorum)
    RPC['rpc1_error'] = True
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-auction')
    pg.fill('#auc-qty', '1'); pg.wait_for_timeout(150)
    pg.tap('#auc-buy-btn'); wait_dlg(pg, 'Buy seats?')
    check('hardening: rpc error retries next endpoint, quote ok',
          '0.222 ETH' in dlg_msg(pg), dlg_msg(pg).replace('\n', ' | ')[:140])
    tap_dlg(pg, 'Cancel'); ctx.close(); RPC['rpc1_error'] = False
    CONFIG_JS[0] = live_config()

    # sponsor URI scheme allowlist (F11)
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-leaderboard')
    pg.evaluate("document.querySelector('#sp-btn').scrollIntoView()")
    pg.fill('#sp-id', 'penclaw-test'); pg.fill('#sp-eth', '0.1')
    pg.fill('#sp-uri', 'javascript:alert(1)')
    pg.tap('#sp-btn'); wait_dlg(pg, 'Manifest URI refused')
    check('hardening: javascript: sponsor URI refused',
          pg.evaluate("window.__txs.length") == 0)
    tap_dlg(pg, 'OK'); ctx.close()

    # indexer board adapter: validated rows render live, meta line shows
    BOARD_JSON[0] = json.dumps({
        'schema': 'modelnet-leaderboard/1', 'generatedAtUtc': '2026-12-25T19:00:00Z',
        'chainId': 1, 'preLaunch': False, 'toBlock': 12345,
        'rows': [{'model': 'Indexer Model A', 'sizeGb': 30, 'escrowEth': 1.5,
                  'sponsors': 2, 'status': 'ESCROWED'},
                 {'model': '<script>bad</script>', 'sizeGb': -1, 'escrowEth': 9,
                  'sponsors': 1, 'status': 'ESCROWED'}]})
    ctx, pg = new_page(b); open_win(pg, 'win-leaderboard')
    pg.wait_for_function(
        "document.querySelector('#lb-table').textContent.includes('Indexer Model A')",
        timeout=8000)
    lb = text(pg, '#lb-table')
    check('hardening: indexer rows render, malformed row dropped',
          'Indexer Model A' in lb and 'bad' not in lb, lb.replace('\n', ' ')[:140])
    check('hardening: board staleness meta visible',
          'to block 12345' in text(pg, '#lb-board-meta'), text(pg, '#lb-board-meta'))
    check('hardening: version/genesis line visible',
          'Terminal v6' in text(pg, '#config-version-line')
          and 'config v7' in text(pg, '#config-version-line')
          and 'genesis' in text(pg, '#config-version-line'),
          text(pg, '#config-version-line')[:160])
    ctx.close(); BOARD_JSON[0] = None

    # ---------- pre-launch regression (real committed config) ----------
    CONFIG_JS[0] = None
    ctx, pg = new_page(b); connect(pg); open_win(pg, 'win-auction')
    pg.tap('#auc-buy-btn'); pg.wait_for_timeout(400)
    check('pre-launch: buy explains, sends nothing',
          dlg_title(pg) == 'Pre-launch' and pg.evaluate("window.__txs.length") == 0, dlg_title(pg))
    tap_dlg(pg, 'OK')
    pg.tap('#win-auction .tb-close'); pg.wait_for_timeout(200)
    open_win(pg, 'win-treasury')
    check('pre-launch: no claim or reward surface',
          pg.locator('#stk-claim-btn').count() == 0 and pg.locator('#stk-earned').count() == 0
          and not vis(pg, '#win-dialog'))
    ctx.close()
    b.close()

server.shutdown()
passed = sum(1 for _, ok, _ in results if ok)
print(f'\n{passed}/{len(results)} passed')
sys.exit(0 if passed == len(results) else 1)
