/**
 * AZKi Moment Search X 紹介用プロモ動画（PC 16:9 + スマホ 9:16）自動生成スクリプト。
 *
 * 必要なツールは output/promo_tools/ に隔離して使う（web/package.json は汚さない）。
 * 実行例:
 *   node tools/promo/render_promo.mjs --url https://azki-moment-search.vercel.app
 *   node tools/promo/render_promo.mjs --url http://127.0.0.1:8765 --only pc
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
    only: null, // 'pc' | 'mobile' | null
    outDir: OUT_DIR,
    fps: 30,
  }
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a === '--url' && argv[i + 1]) opts.url = argv[++i]
    else if (a === '--only' && argv[i + 1]) opts.only = argv[++i]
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

/**
 * ページ上部に AZKi テーマのテロップ帯と、滑らかに動くカスタムカーソルを注入する。
 */
async function injectOverlay(page, { mobile }) {
  await page.evaluate((isMobile) => {
    const barH = isMobile ? 76 : 86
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
        padding: ${isMobile ? '0 14px' : '0 28px'};
        box-shadow: 0 4px 18px rgba(43, 16, 32, 0.28);
        border-bottom: 2px solid #f4348b;
        font-family: "Noto Sans JP", "BIZ UDGothic", "Meiryo", sans-serif;
        box-sizing: border-box;
        overflow: hidden;
      }
      #__promo_bar_inner {
        display: flex;
        flex-direction: column;
        gap: ${isMobile ? '3px' : '4px'};
        transition: opacity 220ms ease, transform 220ms ease;
      }
      #__promo_bar_inner.switching {
        opacity: 0;
        transform: translateY(-6px);
      }
      #__promo_row {
        display: flex;
        align-items: center;
        gap: ${isMobile ? '7px' : '10px'};
      }
      #__promo_pill {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        background: #f4348b;
        color: #ffffff;
        font-weight: 800;
        font-size: ${isMobile ? '11px' : '13px'};
        padding: ${isMobile ? '2px 8px' : '2px 10px'};
        border-radius: 999px;
        letter-spacing: 0.04em;
        flex-shrink: 0;
      }
      #__promo_title {
        font-weight: 800;
        font-size: ${isMobile ? '13.5px' : '22px'};
        line-height: 1.25;
        letter-spacing: 0.01em;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      #__promo_sub {
        font-size: ${isMobile ? '11px' : '14px'};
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
        width: ${isMobile ? '26px' : '22px'};
        height: ${isMobile ? '26px' : '22px'};
        border-radius: 50%;
        background: rgba(244, 52, 139, 0.28);
        border: 2.5px solid #f4348b;
        box-shadow: 0 2px 10px rgba(209, 28, 118, 0.45);
        pointer-events: none;
        z-index: 2147483647;
        transform: translate(-50%, -50%) scale(1);
        transition: left 360ms cubic-bezier(0.22, 1, 0.36, 1),
                    top 360ms cubic-bezier(0.22, 1, 0.36, 1),
                    transform 140ms ease,
                    background 140ms ease;
      }
      #__promo_cursor.clicking {
        transform: translate(-50%, -50%) scale(0.72);
        background: rgba(244, 52, 139, 0.58);
      }
      #__promo_endcard {
        position: fixed;
        inset: 0;
        z-index: 2147483645;
        background: linear-gradient(155deg, rgba(43, 16, 32, 0.96) 0%, rgba(109, 11, 60, 0.96) 55%, rgba(209, 28, 118, 0.95) 100%);
        backdrop-filter: blur(8px);
        color: #fff;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        text-align: center;
        padding: 28px;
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
        font-size: ${isMobile ? '12px' : '15px'};
        font-weight: 700;
        padding: 5px 14px;
        border-radius: 999px;
        margin-bottom: 16px;
      }
      #__promo_endcard .ec-title {
        font-size: ${isMobile ? '28px' : '48px'};
        font-weight: 900;
        letter-spacing: 0.02em;
        margin: 0 0 12px;
      }
      #__promo_endcard .ec-lead {
        font-size: ${isMobile ? '14px' : '21px'};
        color: #ffe4f1;
        margin: 0 0 22px;
        line-height: 1.5;
      }
      #__promo_endcard .ec-chips {
        display: flex;
        flex-wrap: wrap;
        justify-content: center;
        gap: 8px;
        margin-bottom: 24px;
      }
      #__promo_endcard .ec-chip {
        background: rgba(255, 255, 255, 0.14);
        border: 1px solid rgba(255, 255, 255, 0.3);
        padding: ${isMobile ? '5px 11px' : '7px 16px'};
        border-radius: 999px;
        font-size: ${isMobile ? '12px' : '15px'};
        font-weight: 700;
      }
      #__promo_endcard .ec-note {
        font-size: ${isMobile ? '11px' : '14px'};
        color: rgba(255, 228, 241, 0.85);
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

    const ec = document.createElement('div')
    ec.id = '__promo_endcard'
    ec.innerHTML = `
      <div class="ec-badge">非公式ファンツール・PC / スマホ対応</div>
      <h2 class="ec-title">AZKi Moment Search</h2>
      <p class="ec-lead">「あの名言どの配信だっけ？」を<br/>すぐ見つけて、その秒数から YouTube 再生</p>
      <div class="ec-chips">
        <span class="ec-chip">辞書補正 &amp; AI修正</span>
        <span class="ec-chip">ひらがな読み検索</span>
        <span class="ec-chip">前後の発言チェック</span>
        <span class="ec-chip">タイムスタンプ対応</span>
      </div>
      <div class="ec-note">※ YouTube自動字幕ベースのため誤りを含みます</div>
    `
    document.body.appendChild(ec)
  }, mobile)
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
      }, 180)
    },
    { pill, title, sub },
  )
  await sleep(240)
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
  await sleep(400)
}

async function visualClick(page, locator) {
  await locator.scrollIntoViewIfNeeded()
  await sleep(120)
  await moveCursorToLocator(page, locator)
  await page.evaluate(() => {
    const c = document.getElementById('__promo_cursor')
    if (c) c.classList.add('clicking')
  })
  await sleep(110)
  await locator.click()
  await sleep(120)
  await page.evaluate(() => {
    const c = document.getElementById('__promo_cursor')
    if (c) c.classList.remove('clicking')
  })
  await sleep(180)
}

async function smoothType(page, inputLocator, text, charDelay = 95) {
  await visualClick(page, inputLocator)
  await inputLocator.fill('')
  for (const ch of text) {
    await inputLocator.type(ch, { delay: 0 })
    await sleep(charDelay)
  }
  await sleep(220)
}

async function runSearch(page, query, charDelay = 85) {
  const clearBtn = page.locator('button.clear')
  if (await clearBtn.isVisible().catch(() => false)) {
    await visualClick(page, clearBtn)
  }
  const input = page.locator('#q')
  await smoothType(page, input, query, charDelay)
  const submitBtn = page.locator('form.search button.primary')
  await visualClick(page, submitBtn)
  // 検索結果カードまたは0件表示の描画完了を待つ
  await page.waitForSelector('article.card, .empty, .tabs', { timeout: 10000 }).catch(() => null)
  await sleep(550)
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

async function recordScenario(browser, { url, name, mobile, viewport, scale, outWidth, outHeight, outDir, fps }) {
  const shotsDir = path.join(outDir, 'shots')
  fs.mkdirSync(shotsDir, { recursive: true })

  const context = await browser.newContext({
    viewport,
    deviceScaleFactor: scale,
    locale: 'ja-JP',
    isMobile: mobile,
    hasTouch: mobile,
    bypassCSP: true,
  })
  const page = await context.newPage()
  await page.goto(url, { waitUntil: 'networkidle', timeout: 30000 })
  await page.waitForSelector('#q', { timeout: 15000 })
  await injectOverlay(page, { mobile })
  await assertNoAdminUi(page)

  const mp4Path = path.join(outDir, `azki_moment_search_${name}.mp4`)
  const recorder = await startCdpRecorder(context, page, { outWidth, outHeight, mp4Path, fps })

  // --- Opening ---
  await setTelop(
    page,
    mobile ? 'スマホ対応' : 'PC対応',
    'AZKiの配信から「あの発言」を秒で検索',
    '約600配信の自動字幕＆タイムスタンプを横断検索',
  )
  await sleep(1600)
  await page.screenshot({ path: path.join(shotsDir, `${name}_01_home.png`) })

  // --- Scene 1: おちちつついて（噛み名言・初出もヒット） ---
  await setTelop(
    page,
    'STEP 1/3',
    '「おちちつついて」の初出も一発ヒット',
    '自動字幕の誤変換を辞書補正して検索可能に',
  )
  await runSearch(page, 'おちちつついて', 85)
  await assertNoAdminUi(page)
  await sleep(1200)
  await page.screenshot({ path: path.join(shotsDir, `${name}_02_ochichi.png`) })
  // 少しスクロールして複数カードを見せる
  await page.evaluate(() => window.scrollBy({ top: 180, behavior: 'smooth' }))
  await sleep(1400)
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
  await sleep(450)

  // --- Scene 2: 無理無理かたつむり（読み一致＋前後の発言） ---
  await setTelop(
    page,
    'STEP 2/3',
    '「無理無理かたつむり」前後の会話も確認',
    '表記ゆれ・句読点があっても読み一致でヒット',
  )
  await runSearch(page, '無理無理かたつむり', 80)
  await sleep(900)
  const firstCtxBtn = page.locator('article.card button.ghost', { hasText: '前後の発言' }).first()
  if (await firstCtxBtn.isVisible().catch(() => false)) {
    await visualClick(page, firstCtxBtn)
    await sleep(1400)
    await page.screenshot({ path: path.join(shotsDir, `${name}_03_katatsumuri_ctx.png`) })
    await page.evaluate(() => window.scrollBy({ top: 220, behavior: 'smooth' }))
    await sleep(1500)
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
    await sleep(450)
  }

  // --- Scene 3: ワールドオブタンクス（AI修正＋字幕原文確認＋YouTube再生） ---
  await setTelop(
    page,
    'STEP 3/3',
    'AI修正で誤認識もヒット→その秒数へ',
    '「ワールドオプダンクス」も自動で補正して検索対象に',
  )
  await runSearch(page, 'ワールドオブタンクス', 75)
  await sleep(1000)
  // 2枚目（AI修正でヒットした 7:01:23）の「字幕原文を見る」を開いて「ワールドオプダンクス→ワールドオブタンクス」を見せる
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
    if (!mobile) {
      await page.evaluate(() => window.scrollBy({ top: 180, behavior: 'smooth' }))
    }
    await sleep(1600)
  }
  await page.screenshot({ path: path.join(shotsDir, `${name}_04_wot_ai.png`) })
  const ytLink = (await aiOnlyCard.count())
    ? aiOnlyCard.locator('a.ghost', { hasText: 'YouTube' }).first()
    : page.locator('article.card a.ghost', { hasText: 'YouTube' }).first()
  if (await ytLink.isVisible().catch(() => false)) {
    await moveCursorToLocator(page, ytLink)
    await sleep(1100)
  }

  // --- Ending Card ---
  await page.evaluate(() => {
    const c = document.getElementById('__promo_cursor')
    if (c) c.style.opacity = '0'
    const ec = document.getElementById('__promo_endcard')
    if (ec) ec.classList.add('visible')
  })
  await sleep(2600)
  await page.screenshot({ path: path.join(shotsDir, `${name}_05_endcard.png`) })

  const frames = await recorder.stop()
  await context.close()
  const stat = fs.statSync(mp4Path)
  console.log(
    `rendered ${mp4Path} (${(stat.size / 1024 / 1024).toFixed(2)} MB, ${frames} frames, ~${(frames / fps).toFixed(1)}s)`,
  )
  return mp4Path
}

async function main() {
  const opts = parseArgs(process.argv.slice(2))
  fs.mkdirSync(opts.outDir, { recursive: true })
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
    const plans = [
      {
        key: 'pc',
        name: 'pc_16x9',
        mobile: false,
        viewport: { width: 1280, height: 720 },
        scale: 1,
        outWidth: 1280,
        outHeight: 720,
      },
      {
        key: 'mobile',
        name: 'mobile_9x16',
        mobile: true,
        viewport: { width: 390, height: 693 },
        scale: 2,
        outWidth: 720,
        outHeight: 1280,
      },
    ].filter((p) => !opts.only || p.key === opts.only)

    for (const plan of plans) {
      console.log(`\n=== Rendering ${plan.name} (${plan.outWidth}x${plan.outHeight}) ===`)
      await recordScenario(browser, { ...plan, url: opts.url, outDir: opts.outDir, fps: opts.fps })
    }
  } finally {
    await browser.close()
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
