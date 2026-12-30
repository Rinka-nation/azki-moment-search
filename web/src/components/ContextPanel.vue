<script lang="ts">
import type { ContextUtterance } from '@/api'

const CACHE_LIMIT = 50
const contextCache = new Map<string, ContextUtterance[]>()
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import { contextApi } from '@/api'

const props = defineProps<{ videoId: string; ms: number }>()
const emit = defineEmits<{ seek: [sec: number] }>()

const items = ref<ContextUtterance[]>([])
const error = ref('')
const loading = ref(true)
const box = ref<HTMLElement | null>(null)
let controller: AbortController | null = null

function fmt(ms: number) {
  const s = Math.floor(ms / 1000)
  return `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}

const rows = computed(() =>
  items.value.map((u) => ({
    id: u.id,
    label: fmt(u.start_ms),
    current: Math.abs(u.start_ms - props.ms) < 1000,
    seekSec: Math.max(0, u.start_ms / 1000 - 2),
    text: u.text,
    ai: u.ai,
    textRaw: u.text_raw,
  })),
)

async function scrollToCurrent() {
  await nextTick()
  box.value?.querySelector<HTMLElement>('li.current')?.scrollIntoView?.({ block: 'center' })
}

onMounted(async () => {
  const key = `${props.videoId}:${props.ms}`
  const cached = contextCache.get(key)
  if (cached) {
    items.value = cached
    loading.value = false
    await scrollToCurrent()
    return
  }
  const ctrl = new AbortController()
  controller = ctrl
  try {
    const got = (await contextApi(props.videoId, props.ms, ctrl.signal)).utterances
    if (ctrl.signal.aborted) return
    items.value = got
    contextCache.set(key, got)
    while (contextCache.size > CACHE_LIMIT) contextCache.delete(contextCache.keys().next().value!)
  } catch (e) {
    if (ctrl.signal.aborted || (e instanceof DOMException && e.name === 'AbortError')) return
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (!ctrl.signal.aborted) loading.value = false
  }
  if (!ctrl.signal.aborted) await scrollToCurrent()
})

onBeforeUnmount(() => {
  controller?.abort()
  controller = null
})
</script>

<template>
  <div ref="box" class="context">
    <p v-if="loading" class="muted">読み込み中…</p>
    <p v-else-if="error" class="muted">前後の発言を取得できませんでした: {{ error }}</p>
    <p v-else-if="rows.length === 0" class="muted">前後 30 秒に字幕がありません</p>
    <ol v-else>
      <li v-for="u in rows" :key="u.id" :class="{ current: u.current }">
        <button type="button" :title="`${u.label} から再生`" @click="emit('seek', u.seekSec)">
          {{ u.label }}
        </button>
        <span>{{ u.text }}<span v-if="u.ai" class="ai" :title="`AI修正。字幕では「${u.textRaw}」`">AI修正</span></span>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.context {
  max-height: 260px;
  overflow-y: auto;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  font-size: 13px;
}

ol {
  margin: 0;
  padding: 0;
  list-style: none;
}

li {
  display: flex;
  gap: 8px;
  padding: 2px 4px;
  border-radius: 6px;
}

.ai {
  margin-left: 6px;
  padding: 0 5px;
  border: 1px solid var(--ai);
  border-radius: 999px;
  color: var(--ai);
  font-size: 11px;
  font-weight: 700;
}

li.current {
  background: var(--accent-soft);
  font-weight: 700;
}

li button {
  flex: none;
  padding: 0;
  border: none;
  background: none;
  color: var(--accent-strong);
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}

.muted {
  margin: 0;
  color: var(--text-muted);
}
</style>
