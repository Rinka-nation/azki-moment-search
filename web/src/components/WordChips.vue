<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const MAX_ROWS = 3
// jsdom などレイアウト計算が無い環境向けのフォールバック件数
const FALLBACK_LIMIT = 15

const props = defineProps<{
  words: { word: string; count: number }[]
  active: string
}>()

const emit = defineEmits<{
  select: [word: string]
}>()

const container = ref<HTMLElement | null>(null)
const expanded = ref(false)
// 折りたたんだときに表示する件数（null なら全件表示・ボタン不要）
const limit = ref<number | null>(null)

const visibleWords = computed(() =>
  expanded.value || limit.value === null ? props.words : props.words.slice(0, limit.value),
)
const hiddenCount = computed(() =>
  limit.value === null ? 0 : Math.max(0, props.words.length - limit.value),
)

function measure() {
  const el = container.value
  if (!el) return
  const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('button[data-chip]'))
  if (chips.length === 0) {
    limit.value = null
    return
  }

  // レイアウト情報が取れない環境（テストの jsdom 等）では件数で判定する
  const hasLayout = chips.some((c) => c.offsetHeight > 0 || c.offsetWidth > 0)
  if (!hasLayout) {
    limit.value = props.words.length > FALLBACK_LIMIT ? FALLBACK_LIMIT : null
    return
  }

  // 各チップの offsetTop から行番号を数える（±2px 以内は同じ行とみなす）
  const rowTops: number[] = []
  let cutoff = chips.length
  for (let i = 0; i < chips.length; i++) {
    const top = chips[i]!.offsetTop
    if (rowTops.length === 0 || Math.abs(top - rowTops[rowTops.length - 1]!) > 2) {
      rowTops.push(top)
    }
    if (rowTops.length > MAX_ROWS) {
      cutoff = i
      break
    }
  }

  if (cutoff >= chips.length) {
    limit.value = null
    return
  }

  // 「さらに表示」ボタンが 3 行目に収まるよう、必要に応じて 1〜2 チップ分の余白を空ける
  const row3Top = rowTops[MAX_ROWS - 1]!
  const toggleWidth = 116
  const containerRight = el.clientWidth
  let adjusted = cutoff
  while (adjusted > 1) {
    const last = chips[adjusted - 1]!
    if (Math.abs(last.offsetTop - row3Top) > 2) break
    if (last.offsetLeft + last.offsetWidth + 6 + toggleWidth <= containerRight) break
    adjusted -= 1
  }
  limit.value = adjusted
}

async function recalc() {
  // 全件を一度 DOM に並べて正確な折り返し位置を測る
  const prevExpanded = expanded.value
  expanded.value = true
  await nextTick()
  measure()
  const activeIdx = props.active ? props.words.findIndex((w) => w.word === props.active) : -1
  if (limit.value !== null && activeIdx >= limit.value) {
    expanded.value = true
  } else {
    expanded.value = prevExpanded
  }
}

let ro: ResizeObserver | null = null
onMounted(() => {
  recalc()
  if (typeof ResizeObserver !== 'undefined' && container.value) {
    ro = new ResizeObserver(() => {
      if (!expanded.value) recalc()
    })
    ro.observe(container.value)
  }
})

onBeforeUnmount(() => {
  ro?.disconnect()
})

watch(
  () => props.words,
  async () => {
    expanded.value = false
    await recalc()
  },
)

watch(
  () => props.active,
  (word) => {
    if (!word || limit.value === null) return
    const idx = props.words.findIndex((w) => w.word === word)
    if (idx >= limit.value) expanded.value = true
  },
)
</script>

<template>
  <div ref="container" class="word-chips">
    <button
      v-for="w in visibleWords"
      :key="w.word"
      type="button"
      data-chip
      :class="{ active: active === w.word }"
      :aria-pressed="active === w.word"
      @click="emit('select', w.word)"
    >
      {{ w.word }} <span class="count">{{ w.count.toLocaleString() }}</span>
    </button>
    <button
      v-if="hiddenCount > 0"
      type="button"
      class="toggle"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{ expanded ? '折りたたむ' : `さらに表示（+${hiddenCount}）` }}
    </button>
  </div>
</template>

<style scoped>
.word-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 0 12px;
}

.word-chips button {
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--surface);
  color: var(--text-muted);
  font-size: 12px;
  cursor: pointer;
}

.word-chips button.active {
  border-color: var(--accent);
  color: var(--accent);
}

.word-chips button.toggle {
  border-style: dashed;
  background: none;
  color: var(--accent-strong);
}

.word-chips button.toggle:hover {
  border-color: var(--accent);
}
</style>
