<script setup lang="ts">
import { computed } from 'vue'

import type { Member } from '@/api'
import { useMembers } from '@/composables/useMembers'
import { emojiCount, nickParts } from '@/memberCell'

// 推しマークの一覧。押すと、その人を AZKi がいちばんよく呼ぶ呼び名（決めた人はその呼び名）で検索し、関連語タブを開く。
// 期生ごとに 1 行ずつ並べる（2026-11-15 霧島リンカさん。並びは非公式 wiki のメンバー一覧に合わせ、卒業した人も
// 元の期生に置く。build が config/dictionary/related/member_list.toml から作る）。
// スマホでも 1 つの期生が 1 行に収まるよう、列の数をいちばん人数の多い期生に揃え（MAX_COLS まで）、
// 推しマークと呼び名はマスの幅に合わせて小さくする。一覧はサイトを開いたときに読み始めている（useMembers）
const MAX_COLS = 6
const emit = defineEmits<{ pick: [member: Member] }>()

const { members, groups, error } = useMembers()

// 推しマークが無い人は名前の頭の 2 文字
function face(m: Member) {
  return m.mark || m.name.slice(0, 2)
}

// 1 マス分。--n は推しマークの絵文字の数、--len は呼び名の語幹と語尾の長い方の文字数（大きさの計算に使う）
function cell(m: Member) {
  const [stem, suffix] = nickParts(m.nickname)
  const style = { '--n': emojiCount(face(m)), '--len': Math.max(stem.length, suffix.length, 1) }
  return { member: m, face: face(m), stem, suffix, style }
}

const rows = computed(() => {
  const list = members.value ?? []
  const byName = new Map(list.map((m) => [m.name, m]))
  // 期生の並びが無い（2026-11-15 より前の build の）ときは 1 つにまとめる
  const gs = groups.value.length ? groups.value : [{ name: '', members: list.map((m) => m.name) }]
  return gs.map((g) => ({
    name: g.name,
    cells: g.members.flatMap((n) => {
      const m = byName.get(n)
      return m ? [cell(m)] : []
    }),
  }))
})
const cols = computed(() => Math.min(MAX_COLS, Math.max(1, ...rows.value.map((r) => r.cells.length))))
</script>

<template>
  <div class="picker">
    <p class="hint">選ぶと AZKi さんがよく使う呼び名で検索し、関連する話題も表示します</p>
    <p v-if="error" class="hint">読み込めませんでした: {{ error }}</p>
    <p v-else-if="!members" class="hint">読み込み中…</p>
    <ul v-else class="groups" :style="{ '--cols': cols }">
      <li v-for="g in rows" :key="g.name" class="group">
        <p v-if="g.name" class="label">{{ g.name }}</p>
        <ul class="row" :aria-label="g.name || undefined">
          <li v-for="c in g.cells" :key="c.member.name">
            <button
              type="button"
              class="cell"
              :style="c.style"
              :title="`${c.member.name}（${c.member.nickname} で検索）`"
              @click="emit('pick', c.member)"
            >
              <span class="mark" :class="{ text: !c.member.mark }" aria-hidden="true">{{ c.face }}</span>
              <span class="nick">{{ c.stem }}<wbr />{{ c.suffix }}</span>
            </button>
          </li>
        </ul>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.picker {
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
  box-shadow: var(--shadow);
}

.hint {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--text-muted);
}

/* 期生のまとまり。PC は横に 2〜3 つ、スマホは 1 つずつ */
.groups {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr));
  gap: 10px 20px;
  /* PC（期生のまとまりが横に 3 つ）では全部が入る高さ（18 期生で 547px、2026-11-15） */
  max-height: min(64vh, 560px);
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
  overscroll-behavior: contain;
}

.label {
  margin: 0 0 2px 3px;
  font-size: 11px;
  font-weight: 700;
  line-height: 1.4;
  color: var(--text-muted);
}

/* 1 つの期生が 1 行。列の数は全部の期生で同じにして、マスの幅を揃える */
.row {
  display: grid;
  grid-template-columns: repeat(var(--cols), minmax(0, 1fr));
  margin: 0;
  padding: 0;
  list-style: none;
}

.cell {
  container-type: inline-size;
  display: grid;
  align-content: start;
  justify-items: center;
  gap: 2px;
  width: 100%;
  height: 100%;
  padding: 4px 0;
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  cursor: pointer;
}

/* 枠線はマスの幅を使わないよう内側の影で描く */
.cell:hover {
  background: var(--surface-2);
  box-shadow: inset 0 0 0 1px var(--border);
}

/* 推しマークは絵文字の数（--n）で割った大きさまで。🐻💿 や 💬🔁🩵 も 1 マスに収める。
   絵文字 1 つの幅は文字の大きさの約 1.37 倍（Windows の Segoe UI Emoji で実測、2026-11-15）なので 1.4 で割る */
.mark {
  font-family: 'Apple Color Emoji', 'Segoe UI Emoji', 'Noto Color Emoji', var(--font);
  font-size: 20px;
  font-size: min(24px, 100cqi / var(--n) / 1.4);
  line-height: 28px;
  font-variant-emoji: emoji;
  white-space: nowrap;
}

.mark.text {
  font-size: 13px;
  font-weight: 700;
  color: var(--accent-strong);
}

/* 呼び名は語尾の前でだけ改行し（keep-all と wbr）、語幹か語尾のいちばん長い方（--len）が 1 行に収まる大きさにする。
   隣のマスの呼び名と続けて読めないよう、両側に 3px ずつ空ける（7px は余白 6px と端数の分） */
.nick {
  box-sizing: border-box;
  max-width: 100%;
  padding-inline: 3px;
  font-size: 10px;
  font-size: min(11px, (100cqi - 7px) / var(--len));
  line-height: 1.25;
  color: var(--text-muted);
  text-align: center;
  word-break: keep-all;
  overflow-wrap: anywhere;
}

@media (width < 520px) {
  .picker {
    padding: 10px 4px;
  }

  .hint {
    margin-inline: 4px;
  }
}
</style>
