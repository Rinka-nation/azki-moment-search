/**
 * AZKi Moment Search X 紹介用プロモ動画（統合版 16:9・1280x720）自動生成スクリプト。
 *
 * 構成（約 55 秒）:
 *   0. オープニング（トップ画面）
 *   1. 通常検索: こんあずき / 無理無理かたつむり / ワールドオブタンクス（AI修正＋誤記注意）
 *   2. ホロメンから探す: 78 人一覧 → ときのそら（SorAZ・あん肝）→ 風真いろは（あずいろ・holoX）
 *   3. タイムスタンプ: 悲鳴助かる → タイムスタンプ 590 件（霧島リンカのタイムスタンプ収録）
 *   4. 条件検索: 条件パネルを開いてさらっと紹介
 *   5. スマホ対応: 実機スマホ画面モック ＋ 機能カード 4 枚を並べてアピール
 *   6. 終了画面: 非公式明記 ＋ YouTube 自動字幕・AI 補正の誤記注意
 *
 * 実行例:
 *   node tools/promo/render_promo.mjs --url https://azki-moment-search.vercel.app
 */

import { spawn } from 'node:child_process'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(__dirname, '..', '..')
const TOOLS_NODE_MODULES = path.join(ROOT, 'output', 'promo_tools', 'node_modules')
const OUT_DIR = path.join(ROOT, 'output', 'promo')

const require = createRequire(path.join(TOOLS_NODE_MODULES, '_anchor.js'))
const { chromium } = require('playwright-core')
const ffmpegPath = require('ffmpeg-static')

function parseArgs(argv) {
  const opts = {
    url: 'https://azki-moment-search.vercel.app',
    outDir: OUT_DIR,
    fps: 30,
  }
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a === '--url' && argv[i + 1]) opts.url = argv[++i]
    else if (a === '--out-dir' && argv[i + 1]) opts.outDir = path.resolve(argv[++i])
    else if (a === '--fps' && argv[i + 1]) opts.fps = Number(argv[++i]) || 30
  }
  return opts
}

function findBrowserExecutable() {
  const candidates = [
    process.env.PROMO_BROWSER,
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
    '/usr/bin/chromium',
    '/usr/bin/google-chrome',
  ].filter(Boolean)
  for (const p of candidates) {
    if (fs.existsSync(p)) return p
  }
  return undefined
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const escapeRegExp = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/**
 * パート 5「スマホでも同じ機能が使用可能」でモック枠内に表示する実機スマホ画面を事前キャプチャする。
 */
async function captureMobileShowcaseDataUrl(browser, baseUrl) {
  const ctx = await browser.newContext({
    viewport: { width: 390, height: 780 },
    deviceScaleFactor: 2,
    locale: 'ja-JP',
    isMobile: true,
    hasTouch: true,
  })
  const page = await ctx.newPage()
  const target = `${baseUrl.replace(/\/$/, '')}/?q=${encodeURIComponent('AZKi')}&tab=related`
  await page.goto(target, { waitUntil: 'networkidle', timeout: 30000 })
  await page.waitForSelector('.word-chips button[data-chip]', { timeout: 15000 }).catch(() => null)
  await sleep(400)
  const buf = await page.screenshot({ type: 'png' })
  await ctx.close()
  return `data:image/png;base64,${buf.toString('base64')}`
}

/**
 * 上部テロップ帯・カスタムカーソル・スマホ対応スライド・終了画面を DOM 注入する。
 */
async function injectOverlay(page, mobileShotDataUrl) {
  await page.evaluate((mobileImg) => {
    const barH = 86
    const style = document.createElement('style')
    style.id = '__promo_style'
    style.textContent = `
      html, body {
        scroll-behavior: smooth !important;
      }
      body {
        padding-top: ${barH}px !important;
      }
      header.topbar, .topbar {
        top: ${barH}px !important;
      }
      #__promo_bar {
        position: fixed;
        top: 0;
        left: 0;
        right: 0;
        height: ${barH}px;
        z-index: 2147483640;
        background: linear-gradient(135deg, #2b1020 0%, #6d0b3c 55%, #a3125b 100%);
        color: #ffffff;
        display: flex;
        flex-direction: column;
        justify-content: center;
        padding: 0 28px;
        box-shadow: 0 4px 18px rgba(43, 16, 32, 0.28);
        border-bottom: 2px solid #f4348b;
        font-family: "Noto Sans JP", "BIZ UDGothic", "Meiryo", sans-serif;
        box-sizing: border-box;
        overflow: hidden;
      }
      #__promo_bar_inner {
        display: flex;
        flex-direction: column;
        gap: 4px;
        transition: opacity 200ms ease, transform 200ms ease;
      }
      #__promo_bar_inner.switching {
        opacity: 0;
        transform: translateY(-6px);
      }
      #__promo_row {
        display: flex;
        align-items: center;
        gap: 10px;
      }
      #__promo_pill {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        background: #f4348b;
        color: #ffffff;
        font-weight: 800;
        font-size: 13px;
        padding: 2px 11px;
        border-radius: 999px;
        letter-spacing: 0.04em;
        flex-shrink: 0;
      }
      #__promo_title {
        font-weight: 800;
        font-size: 21px;
        line-height: 1.25;
        letter-spacing: 0.01em;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      #__promo_sub {
        font-size: 13.5px;
        color: #ffd6e8;
        font-weight: 500;
        line-height: 1.3;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      #__promo_cursor {
        position: fixed;
        top: -40px;
        left: -40px;
        width: 22px;
        height: 22px;
        border-radius: 50%;
        background: rgba(244, 52, 139, 0.28);
        border: 2.5px solid #f4348b;
        box-shadow: 0 2px 10px rgba(209, 28, 118, 0.45);
        pointer-events: none;
        z-index: 2147483647;
        transform: translate(-50%, -50%) scale(1);
        transition: left 320ms cubic-bezier(0.22, 1, 0.36, 1),
                    top 320ms cubic-bezier(0.22, 1, 0.36, 1),
                    transform 130ms ease,
                    background 130ms ease,
                    opacity 220ms ease;
      }
      #__promo_cursor.clicking {
        transform: translate(-50%, -50%) scale(0.72);
        background: rgba(244, 52, 139, 0.58);
      }

      /* --- Part 5: スマホでも同じ機能が使用可能 スライド --- */
      #__promo_mobile_showcase {
        position: fixed;
        top: ${barH}px;
        left: 0;
        right: 0;
        bottom: 0;
        z-index: 2147483642;
        background: radial-gradient(circle at 18% 20%, #ffd6e8 0%, #fff4f9 48%, #fff9fc 100%);
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 44px;
        padding: 24px 48px;
        box-sizing: border-box;
        font-family: "Noto Sans JP", "BIZ UDGothic", "Meiryo", sans-serif;
        opacity: 0;
        pointer-events: none;
        transition: opacity 420ms ease;
      }
      #__promo_mobile_showcase.visible {
        opacity: 1;
      }
      #__promo_mobile_showcase .phone-wrap {
        flex-shrink: 0;
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 8px;
      }
      #__promo_mobile_showcase .phone-frame {
        position: relative;
        width: 280px;
        height: 556px;
        border-radius: 38px;
        padding: 10px;
        background: linear-gradient(160deg, #34212d 0%, #1c1018 100%);
        box-shadow: 0 18px 42px rgba(109, 11, 60, 0.24), 0 0 0 2px rgba(244, 52, 139, 0.25);
        box-sizing: border-box;
      }
      #__promo_mobile_showcase .phone-notch {
        position: absolute;
        top: 15px;
        left: 50%;
        transform: translateX(-50%);
        width: 78px;
        height: 16px;
        border-radius: 999px;
        background: #1c1018;
        z-index: 2;
      }
      #__promo_mobile_showcase .phone-screen {
        width: 100%;
        height: 100%;
        border-radius: 28px;
        overflow: hidden;
        background: #fff9fc;
        padding-top: 24px;
        box-sizing: border-box;
      }
      #__promo_mobile_showcase .phone-screen img {
        width: 100%;
        height: 100%;
        object-fit: cover;
        object-position: top center;
        display: block;
      }
      #__promo_mobile_showcase .cards-pane {
        flex: 1;
        max-width: 760px;
        display: flex;
        flex-direction: column;
        gap: 14px;
      }
      #__promo_mobile_showcase .pane-kicker {
        display: inline-flex;
        align-self: flex-start;
        background: #fde4ef;
        color: #a3125b;
        font-size: 13px;
        font-weight: 800;
        padding: 4px 12px;
        border-radius: 999px;
      }
      #__promo_mobile_showcase .pane-heading {
        margin: 0;
        font-size: 28px;
        font-weight: 900;
        color: #2b1b24;
        line-height: 1.3;
      }
      #__promo_mobile_showcase .pane-heading em {
        font-style: normal;
        color: #d11c76;
      }
      #__promo_mobile_showcase .card-grid {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 14px;
      }
      #__promo_mobile_showcase .feat-card {
        background: #ffffff;
        border: 1.5px solid #f6dbe7;
        border-radius: 16px;
        padding: 16px 18px;
        box-shadow: 0 6px 20px rgba(120, 20, 70, 0.08);
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      #__promo_mobile_showcase .feat-top {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      #__promo_mobile_showcase .feat-tag {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        font-size: 11px;
        font-weight: 800;
        padding: 2px 9px;
        border-radius: 999px;
        background: #fde4ef;
        color: #a3125b;
      }
      #__promo_mobile_showcase .feat-tag.ts {
        background: #ece6fb;
        color: #5a3fa6;
      }
      #__promo_mobile_showcase .feat-tag.ai {
        background: #e2f4f1;
        color: #1d6f64;
      }
      #__promo_mobile_showcase .feat-title {
        font-size: 17px;
        font-weight: 800;
        color: #2b1b24;
      }
      #__promo_mobile_showcase .feat-desc {
        margin: 0;
        font-size: 13px;
        line-height: 1.5;
        color: #6f5a65;
      }
      #__promo_mobile_showcase .pane-foot {
        margin: 2px 0 0;
        font-size: 12.5px;
        color: #6f5a65;
      }

      /* --- Part 6: 終了画面 --- */
      #__promo_endcard {
        position: fixed;
        inset: 0;
        z-index: 2147483645;
        background: linear-gradient(155deg, rgba(43, 16, 32, 0.97) 0%, rgba(109, 11, 60, 0.97) 55%, rgba(209, 28, 118, 0.96) 100%);
        backdrop-filter: blur(8px);
        color: #fff;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        text-align: center;
        padding: 32px;
        font-family: "Noto Sans JP", "BIZ UDGothic", "Meiryo", sans-serif;
        opacity: 0;
        pointer-events: none;
        transition: opacity 420ms ease;
      }
      #__promo_endcard.visible {
        opacity: 1;
      }
      #__promo_endcard .ec-badge {
        background: rgba(255, 255, 255, 0.16);
        border: 1px solid rgba(255, 214, 232, 0.45);
        color: #ffd6e8;
        font-size: 15px;
        font-weight: 700;
        padding: 5px 16px;
        border-radius: 999px;
        margin-bottom: 16px;
      }
      #__promo_endcard .ec-title {
        font-size: 50px;
        font-weight: 900;
        letter-spacing: 0.02em;
        margin: 0 0 12px;
      }
      #__promo_endcard .ec-lead {
        font-size: 21px;
        color: #ffe4f1;
        margin: 0 0 22px;
        line-height: 1.5;
      }
      #__promo_endcard .ec-chips {
        display: flex;
        flex-wrap: wrap;
        justify-content: center;
        gap: 10px;
        margin-bottom: 26px;
      }
      #__promo_endcard .ec-chip {
        background: rgba(255, 255, 255, 0.14);
        border: 1px solid rgba(255, 255, 255, 0.32);
        padding: 7px 16px;
        border-radius: 999px;
        font-size: 15px;
        font-weight: 700;
      }
      #__promo_endcard .ec-note {
        font-size: 14px;
        line-height: 1.6;
        color: rgba(255, 232, 244, 0.92);
        background: rgba(0, 0, 0, 0.22);
        border: 1px solid rgba(255, 214, 232, 0.25);
        padding: 10px 20px;
        border-radius: 12px;
      }
    `
    document.head.appendChild(style)

    const bar = document.createElement('div')
    bar.id = '__promo_bar'
    bar.innerHTML = `
      <div id="__promo_bar_inner">
        <div id="__promo_row">
          <span id="__promo_pill">DEMO</span>
          <span id="__promo_title">AZKiの配信から「あの発言」を秒で検索</span>
        </div>
        <div id="__promo_sub">約600配信の自動字幕＆タイムスタンプを横断検索（非公式ファンツール）</div>
      </div>
    `
    document.body.appendChild(bar)

    const cursor = document.createElement('div')
    cursor.id = '__promo_cursor'
    document.body.appendChild(cursor)

    const showcase = document.createElement('div')
    showcase.id = '__promo_mobile_showcase'
    showcase.innerHTML = `
      <div class="phone-wrap">
        <div class="phone-frame">
          <div class="phone-notch"></div>
          <div class="phone-screen">
            <img src="${mobileImg}" alt="スマホ版画面" />
          </div>
        </div>
      </div>
      <div class="cards-pane">
        <span class="pane-kicker">PC / スマホ両対応・アプリ不要</span>
        <h2 class="pane-heading">スマホでも<em>同じ機能</em>がそのまま使える</h2>
        <div class="card-grid">
          <div class="feat-card">
            <div class="feat-top">
              <span class="feat-tag ai">辞書 &amp; AI補正</span>
              <span class="feat-title">通常・読み検索</span>
            </div>
            <p class="feat-desc">覚えている言葉やひらがなで即ヒット。表記ゆれや誤認識も辞書＋AI補正でカバー。</p>
          </div>
          <div class="feat-card">
            <div class="feat-top">
              <span class="feat-tag">78人対応</span>
              <span class="feat-title">ホロメンから探す</span>
            </div>
            <p class="feat-desc">期生別の推しマーク一覧から、呼び名・ユニット・曲名などの関連語を一発抽出。</p>
          </div>
          <div class="feat-card">
            <div class="feat-top">
              <span class="feat-tag ts">作者収録</span>
              <span class="feat-title">タイムスタンプ検索</span>
            </div>
            <p class="feat-desc">霧島リンカのタイムスタンプも検索対象。「悲鳴助かる」など名場面をすぐ再生。</p>
          </div>
          <div class="feat-card">
            <div class="feat-top">
              <span class="feat-tag">絞り込み</span>
              <span class="feat-title">条件検索</span>
            </div>
            <p class="feat-desc">検索対象・配信タイトル・期間・完全一致・並び順でピンポイントに絞り込み。</p>
          </div>
        </div>
        <p class="pane-foot">※ YouTube自動字幕とAI補正を使用しているため誤記を含みます。正確な内容は元配信でご確認ください。</p>
      </div>
    `
    document.body.appendChild(showcase)

    const ec = document.createElement('div')
    ec.id = '__promo_endcard'
    ec.innerHTML = `
      <div class="ec-badge">非公式ファンツール・PC / スマホ対応</div>
      <h2 class="ec-title">AZKi Moment Search</h2>
      <p class="ec-lead">「あの名言どの配信だっけ？」を<br/>すぐ見つけて、その秒数から YouTube 再生</p>
      <div class="ec-chips">
        <span class="ec-chip">辞書補正 &amp; AI修正</span>
        <span class="ec-chip">ホロメン関連語（78人）</span>
        <span class="ec-chip">タイムスタンプ収録</span>
        <span class="ec-chip">条件絞り込み</span>
      </div>
      <div class="ec-note">※ 非公式ファンツールです。YouTube自動字幕およびAI補正を使用しているため誤記を含みます。</div>
    `
    document.body.appendChild(ec)
  }, mobileShotDataUrl)
}

async function setTelop(page, pill, title, sub) {
  await page.evaluate(
    ({ pill, title, sub }) => {
      const inner = document.getElementById('__promo_bar_inner')
      if (!inner) return
      inner.classList.add('switching')
      setTimeout(() => {
        const p = document.getElementById('__promo_pill')
        const t = document.getElementById('__promo_title')
        const s = document.getElementById('__promo_sub')
        if (p) p.textContent = pill
        if (t) t.textContent = title
        if (s) s.textContent = sub
        inner.classList.remove('switching')
      }, 170)
    },
    { pill, title, sub },
  )
  await sleep(220)
}

async function moveCursorToLocator(page, locator) {
  const box = await locator.boundingBox()
  if (!box) return
  const x = box.x + box.width / 2
  const y = box.y + box.height / 2
  await page.evaluate(
    ({ x, y }) => {
      const c = document.getElementById('__promo_cursor')
      if (c) {
        c.style.left = `${x}px`
        c.style.top = `${y}px`
      }
    },
    { x, y },
  )
  await sleep(340)
}

async function visualClick(page, locator) {
  await locator.scrollIntoViewIfNeeded()
  await sleep(100)
  await moveCursorToLocator(page, locator)
  await page.evaluate(() => {
    const c = document.getElementById('__promo_cursor')
    if (c) c.classList.add('clicking')
  })
  await sleep(100)
  await locator.click()
  await sleep(100)
  await page.evaluate(() => {
    const c = document.getElementById('__promo_cursor')
    if (c) c.classList.remove('clicking')
  })
  await sleep(160)
}

async function smoothType(page, inputLocator, text, charDelay = 62) {
  await visualClick(page, inputLocator)
  await inputLocator.fill('')
  for (const ch of text) {
    await inputLocator.type(ch, { delay: 0 })
    await sleep(charDelay)
  }
  await sleep(180)
}

async function runSearch(page, query, charDelay = 62) {
  const clearBtn = page.locator('button.clear')
  if (await clearBtn.isVisible().catch(() => false)) {
    await visualClick(page, clearBtn)
  }
  const input = page.locator('#q')
  await smoothType(page, input, query, charDelay)
  const submitBtn = page.locator('form.search button.primary')
  await visualClick(page, submitBtn)
  await page.waitForSelector('article.card, .empty, .tabs', { timeout: 10000 }).catch(() => null)
  await sleep(480)
}

async function clickWordChip(page, word, { dwellMs = 1550, scrollPx = 0 } = {}) {
  const rx = new RegExp(`^${escapeRegExp(word)}\\s`)
  const chip = page.locator('.word-chips button[data-chip]', { hasText: rx }).first()
  if (!(await chip.isVisible().catch(() => false))) {
    const toggle = page.locator('.word-chips button.toggle')
    if (await toggle.isVisible().catch(() => false)) {
      await visualClick(page, toggle)
      await sleep(250)
    }
  }
  if (await chip.isVisible().catch(() => false)) {
    await visualClick(page, chip)
    await page.waitForSelector('article.card', { timeout: 10000 }).catch(() => null)
    if (scrollPx > 0) {
      await sleep(Math.round(dwellMs * 0.45))
      await page.evaluate((px) => window.scrollBy({ top: px, behavior: 'smooth' }), scrollPx)
      await sleep(Math.round(dwellMs * 0.55))
      await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
      await sleep(280)
    } else {
      await sleep(dwellMs)
    }
  }
}

async function assertNoAdminUi(page) {
  const hasAdmin = await page.evaluate(() => document.body.innerText.includes('✎ 直す'))
  if (hasAdmin) {
    throw new Error('管理用ボタン「✎ 直す」が表示されています。公開版または admin 無効の URL を指定してください。')
  }
}

async function startCdpRecorder(context, page, { outWidth, outHeight, mp4Path, fps }) {
  const cdp = await context.newCDPSession(page)
  let latestFrame = await page.screenshot({ type: 'jpeg', quality: 96 })
  let stopped = false

  cdp.on('Page.screencastFrame', (params) => {
    if (!stopped) {
      latestFrame = Buffer.from(params.data, 'base64')
    }
    cdp.send('Page.screencastFrameAck', { sessionId: params.sessionId }).catch(() => {})
  })

  await cdp.send('Page.startScreencast', {
    format: 'jpeg',
    quality: 96,
    maxWidth: outWidth,
    maxHeight: outHeight,
    everyNthFrame: 1,
  })

  const ffArgs = [
    '-y',
    '-f',
    'image2pipe',
    '-vcodec',
    'mjpeg',
    '-framerate',
    String(fps),
    '-i',
    '-',
    '-vf',
    `scale=${outWidth}:${outHeight}:force_original_aspect_ratio=decrease,pad=${outWidth}:${outHeight}:(ow-iw)/2:(oh-ih)/2:color=#2b1020`,
    '-c:v',
    'libx264',
    '-profile:v',
    'high',
    '-level',
    '4.1',
    '-preset',
    'slow',
    '-crf',
    '17',
    '-pix_fmt',
    'yuv420p',
    '-movflags',
    '+faststart',
    '-an',
    mp4Path,
  ]
  const ff = spawn(ffmpegPath, ffArgs, { stdio: ['pipe', 'ignore', 'pipe'] })
  let stderr = ''
  ff.stderr.on('data', (chunk) => {
    stderr += chunk.toString('utf-8')
  })

  let frames = 0
  let writing = false
  const timer = setInterval(() => {
    if (stopped || !latestFrame || writing || ff.stdin.destroyed) return
    writing = true
    const ok = ff.stdin.write(latestFrame, () => {
      writing = false
    })
    frames += 1
    if (!ok) {
      ff.stdin.once('drain', () => {
        writing = false
      })
    }
  }, Math.round(1000 / fps))

  return {
    async stop() {
      stopped = true
      clearInterval(timer)
      await cdp.send('Page.stopScreencast').catch(() => {})
      await cdp.detach().catch(() => {})
      ff.stdin.end()
      const code = await new Promise((resolve) => ff.on('close', resolve))
      if (code !== 0) {
        throw new Error(`ffmpeg failed (${code}):\n${stderr.slice(-1200)}`)
      }
      return frames
    },
  }
}

async function main() {
  const opts = parseArgs(process.argv.slice(2))
  const shotsDir = path.join(opts.outDir, 'shots_unified')
  fs.mkdirSync(shotsDir, { recursive: true })
  const executablePath = findBrowserExecutable()
  console.log(`URL: ${opts.url}`)
  console.log(`Browser: ${executablePath ?? 'playwright default'}`)
  console.log(`FFmpeg: ${ffmpegPath}`)

  const browser = await chromium.launch({
    executablePath,
    headless: true,
    args: ['--disable-gpu-vsync', '--font-render-hinting=none'],
  })

  try {
    console.log('Capturing mobile screenshot for Part 5 showcase...')
    const mobileShotDataUrl = await captureMobileShowcaseDataUrl(browser, opts.url)

    const outWidth = 1280
    const outHeight = 720
    const context = await browser.newContext({
      viewport: { width: outWidth, height: outHeight },
      deviceScaleFactor: 1,
      locale: 'ja-JP',
      bypassCSP: true,
    })
    const page = await context.newPage()
    await page.goto(opts.url, { waitUntil: 'networkidle', timeout: 30000 })
    await page.waitForSelector('#q', { timeout: 15000 })
    await injectOverlay(page, mobileShotDataUrl)
    await assertNoAdminUi(page)

    const mp4Path = path.join(opts.outDir, 'azki_moment_search_promo.mp4')
    const recorder = await startCdpRecorder(context, page, {
      outWidth,
      outHeight,
      mp4Path,
      fps: opts.fps,
    })

    // === 0. オープニング ===
    await setTelop(
      page,
      'DEMO',
      'AZKiの配信から「あの発言」を秒で検索',
      '約600配信の自動字幕＆タイムスタンプを横断検索（非公式ファンツール）',
    )
    await sleep(1900)
    await page.screenshot({ path: path.join(shotsDir, '01_opening.png') })

    // === 1. 通常検索: こんあずき → 無理無理かたつむり → ワールドオブタンクス ===
    await setTelop(
      page,
      '1/5 通常検索',
      'まずは普通に検索「こんあずき」',
      '覚えている言葉を入れるだけで、該当配信と秒数が一瞬でヒット',
    )
    await runSearch(page, 'こんあずき', 70)
    await assertNoAdminUi(page)
    await sleep(900)
    await page.screenshot({ path: path.join(shotsDir, '02_konazki.png') })
    await page.evaluate(() => window.scrollBy({ top: 280, behavior: 'smooth' }))
    await sleep(1150)
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
    await sleep(320)

    await setTelop(
      page,
      '1/5 通常検索',
      '「無理無理かたつむり」表記ゆれも読み一致でヒット',
      '句読点や自動字幕の誤変換があっても、辞書補正＋読み検索で拾えます',
    )
    await runSearch(page, '無理無理かたつむり', 60)
    await sleep(900)
    await page.screenshot({ path: path.join(shotsDir, '03_katatsumuri.png') })
    await page.evaluate(() => window.scrollBy({ top: 300, behavior: 'smooth' }))
    await sleep(1250)
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
    await sleep(320)

    await setTelop(
      page,
      '1/5 通常検索',
      '意外なゲームを語っている一面も「ワールドオブタンクス」',
      'AI補正で「ワールドオプダンクス」もヒット（※自動字幕＋AI補正のため誤記あり）',
    )
    await runSearch(page, 'ワールドオブタンクス', 60)
    await sleep(750)
    const aiOnlyCard = page
      .locator('article.card')
      .filter({ has: page.locator('.badge.ai', { hasText: 'AI修正' }) })
      .filter({ hasNot: page.locator('.badge.match', { hasText: '原文' }) })
      .first()
    const rawBtn = (await aiOnlyCard.count())
      ? aiOnlyCard.locator('button.link', { hasText: '字幕原文を見る' }).first()
      : page.locator('article.card button.link', { hasText: '字幕原文を見る' }).first()
    if (await rawBtn.isVisible().catch(() => false)) {
      await visualClick(page, rawBtn)
      await page.evaluate(() => window.scrollBy({ top: 220, behavior: 'smooth' }))
      await sleep(1700)
    }
    await page.screenshot({ path: path.join(shotsDir, '04_wot_ai.png') })
    const playBtn = (await aiOnlyCard.count())
      ? aiOnlyCard.locator('button.play').first()
      : page.locator('article.card button.play').first()
    if (await playBtn.isVisible().catch(() => false)) {
      await moveCursorToLocator(page, playBtn)
      await sleep(850)
    }
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
    await sleep(350)

    // === 2. ホロメンから探す: ときのそら（SorAZ・あん肝） → 風真いろは（あずいろ・holoX） ===
    await setTelop(
      page,
      '2/5 ホロメンから探す',
      '78人の推しマーク一覧から関連する話題を横断',
      'ホロメンを選ぶと、呼び名・ユニット・曲名などの関連語チップが並びます',
    )
    const membersBtn = page.locator('button.tool', { hasText: 'ホロメンから探す' })
    await visualClick(page, membersBtn)
    await page.waitForSelector('.picker button.cell', { timeout: 10000 })
    await sleep(2200)
    await page.screenshot({ path: path.join(shotsDir, '05_member_picker.png') })

    // ときのそら
    const soraCell = page.locator('.picker button.cell[title^="ときのそら"]').first()
    await visualClick(page, soraCell)
    await page.waitForSelector('.word-chips button[data-chip]', { timeout: 10000 })
    await setTelop(
      page,
      '2/5 ホロメンから探す',
      'ときのそら：「SorAZ」「あん肝」で話題を絞り込み',
      '正式名称 1 チップでカタカナ・ひらがな表記の発言もまとめてヒット',
    )
    await sleep(950)
    await clickWordChip(page, 'SorAZ', { dwellMs: 1850, scrollPx: 220 })
    await page.screenshot({ path: path.join(shotsDir, '06_sora_soraz.png') })
    await clickWordChip(page, 'あん肝', { dwellMs: 1650, scrollPx: 180 })
    await page.screenshot({ path: path.join(shotsDir, '07_sora_ankimo.png') })

    // 風真いろは
    await visualClick(page, membersBtn)
    await page.waitForSelector('.picker button.cell', { timeout: 10000 })
    await sleep(450)
    const irohaCell = page.locator('.picker button.cell[title^="風真いろは"]').first()
    await visualClick(page, irohaCell)
    await page.waitForSelector('.word-chips button[data-chip]', { timeout: 10000 })
    await setTelop(
      page,
      '2/5 ホロメンから探す',
      '風真いろは：「あずいろ」「holoX」で話題を絞り込み',
      'ユニットやコラボ名から、気になるやり取りをすぐ探せます',
    )
    await sleep(950)
    await clickWordChip(page, 'あずいろ', { dwellMs: 1850, scrollPx: 220 })
    await page.screenshot({ path: path.join(shotsDir, '08_iroha_azuiro.png') })
    await clickWordChip(page, 'holoX', { dwellMs: 1650, scrollPx: 180 })
    await page.screenshot({ path: path.join(shotsDir, '09_iroha_holox.png') })

    // === 3. タイムスタンプ: 悲鳴助かる ===
    await setTelop(
      page,
      '3/5 タイムスタンプ',
      '作者（霧島リンカ）のタイムスタンプを収録',
      '「悲鳴助かる」で検索すると、あずきちの良質な悲鳴が 590 件ヒット！',
    )
    await runSearch(page, '悲鳴助かる', 70)
    const tsBtn = page.locator('.others button', { hasText: 'タイムスタンプ' }).first()
    if (await tsBtn.isVisible().catch(() => false)) {
      await visualClick(page, tsBtn)
      await page.waitForSelector('article.card', { timeout: 10000 }).catch(() => null)
      await sleep(1300)
    }
    await page.screenshot({ path: path.join(shotsDir, '10_himei_ts.png') })
    await page.evaluate(() => window.scrollBy({ top: 380, behavior: 'smooth' }))
    await sleep(1650)
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
    await sleep(350)

    // === 4. 条件検索（開いてゆっくり見せる） ===
    await setTelop(
      page,
      '4/5 条件検索',
      '配信タイトル・期間指定・完全一致・並び順にも対応',
      '「条件」から探す対象や時期をピンポイントで絞り込めます',
    )
    const optionsBtn = page.locator('button.tool', { hasText: '条件' })
    await visualClick(page, optionsBtn)
    await page.waitForSelector('.options', { timeout: 5000 }).catch(() => null)
    await sleep(1600)
    await page.screenshot({ path: path.join(shotsDir, '11_options.png') })
    const titleInput = page.locator('.options input[type="text"]').first()
    if (await titleInput.isVisible().catch(() => false)) {
      await moveCursorToLocator(page, titleInput)
      await sleep(1300)
    }
    const exactBox = page.locator('.options input[type="checkbox"]').first()
    if (await exactBox.isVisible().catch(() => false)) {
      await moveCursorToLocator(page, exactBox)
      await sleep(1400)
    }

    // === 5. スマホでも同じ機能が使用可能 ===
    await setTelop(
      page,
      '5/5 スマホ対応',
      'スマホでも PC と同じ機能がそのまま使える',
      'ブラウザだけでサクサク動作・移動中も「あの場面」をすぐチェック',
    )
    await page.evaluate(() => {
      const c = document.getElementById('__promo_cursor')
      if (c) c.style.opacity = '0'
      const s = document.getElementById('__promo_mobile_showcase')
      if (s) s.classList.add('visible')
    })
    await sleep(4800)
    await page.screenshot({ path: path.join(shotsDir, '12_mobile_showcase.png') })

    // === 6. 終了画面 ===
    await page.evaluate(() => {
      const ec = document.getElementById('__promo_endcard')
      if (ec) ec.classList.add('visible')
    })
    await sleep(3600)
    await page.screenshot({ path: path.join(shotsDir, '13_endcard.png') })

    const frames = await recorder.stop()
    await context.close()
    const stat = fs.statSync(mp4Path)
    console.log(
      `rendered ${mp4Path} (${(stat.size / 1024 / 1024).toFixed(2)} MB, ${frames} frames, ~${(frames / opts.fps).toFixed(1)}s)`,
    )
  } finally {
    await browser.close()
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
