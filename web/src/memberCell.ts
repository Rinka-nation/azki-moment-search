// 「ホロメンから探す」のマス（推しマーク + 呼び名）を、スマホの狭いマスにも収めるための計算（2026-11-15）

const graphemes =
  typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function'
    ? new Intl.Segmenter('ja', { granularity: 'grapheme' })
    : null

/** 推しマークの絵文字の数（🐻💿 は 2、🏴‍☠ や 👁‍🗨 は 1）。数が多いほど小さく出してマスに収める */
export function emojiCount(mark: string): number {
  if (!mark) return 1
  if (graphemes) return Math.max(1, [...graphemes.segment(mark)].length)
  // Intl.Segmenter の無い古いブラウザ: ゼロ幅接合子でつながった絵文字と異体字セレクタを 1 つに数える
  return Math.max(1, Array.from(mark.replace(/‍./gu, '').replace(/️/gu, '')).length)
}

// 呼び名の語尾。マスに 1 行で収まらないときは語尾の前で改行する（まつり／ちゃん）
const SUFFIXES = ['ちゃん', 'ちゃま', 'さん', 'くん', '先生', '先輩', '様']
// 語尾の無い呼び名がこの文字数以上なら、真ん中でも改行できるようにする（エリザ／ベス）。
// 1 行のままだと、幅 360px のスマホで 7.4px まで小さくなった（2026-11-15）
const LONG = 5

/** 呼び名を、改行してよい位置で 2 つに分ける（例: まつりちゃん → [まつり, ちゃん]、ラオーラ → [ラオーラ, '']） */
export function nickParts(nickname: string): [string, string] {
  const suffix = SUFFIXES.find((s) => nickname.length > s.length && nickname.endsWith(s))
  if (suffix) return [nickname.slice(0, -suffix.length), suffix]
  if (nickname.length < LONG) return [nickname, '']
  const half = Math.ceil(nickname.length / 2)
  return [nickname.slice(0, half), nickname.slice(half)]
}
