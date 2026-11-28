<template>
  <section class="page" data-testid="education-acceptance">
    <header class="page-head">
      <div>
        <h2>宣教使用受理</h2>
        <p class="page-desc">
          按宣教使用归档凭据汇总年度实际用量。同场活动多份回执只核销一次；没有实际发放证据不计用量。
        </p>
      </div>
      <div class="page-actions">
        <input v-model.number="year" class="year-input" data-testid="acceptance-year" placeholder="报告年份" />
        <button class="btn primary" data-testid="refresh-acceptance" type="button" @click="reload">刷新受理</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">完成项</span>
        <strong class="stat-value" data-testid="completed-count">{{ acceptance.summary.completed_activities }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已核销实际用量</span>
        <strong class="stat-value" data-testid="completed-usage">{{ acceptance.summary.completed_usage }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待补收回执</span>
        <strong class="stat-value" data-testid="supplement-quantity">{{ acceptance.summary.supplement_quantity }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">无发放证据的回执</span>
        <strong class="stat-value" data-testid="unverified-count">{{ acceptance.summary.unverified_activities }}</strong>
      </article>
    </div>

    <h3>完成项（可签认）</h3>
    <table class="data-table">
      <thead>
        <tr><th>活动</th><th>资料出处</th><th>实际用量</th><th>状态</th><th>编制处理</th></tr>
      </thead>
      <tbody>
        <tr v-for="item in acceptance.completed_items" :key="item.activity_key" :data-testid="`completed-${item.activity_key}`">
          <td>{{ item.activity_name || item.activity_key }}</td>
          <td>{{ item.material_name }} <span class="muted">{{ item.material_source }}</span></td>
          <td>{{ item.usage }}</td>
          <td>{{ item.signed_off ? '已签认' : item.status }}</td>
          <td class="row-actions">
            <button class="link" type="button" :data-testid="`sign-${item.activity_key}`" @click="decide(item, '签认')">签认</button>
            <button class="link" type="button" :data-testid="`handover-${item.activity_key}`" @click="decide(item, '交接')">交接</button>
          </td>
        </tr>
        <tr v-if="!acceptance.completed_items.length">
          <td colspan="5" class="empty-state">暂无已结项的宣教使用</td>
        </tr>
      </tbody>
    </table>

    <h3>待补收项</h3>
    <table class="data-table">
      <thead>
        <tr><th>活动</th><th>资料出处</th><th>已发放</th><th>已核销</th><th>待补收</th><th>原因</th></tr>
      </thead>
      <tbody>
        <tr v-for="item in acceptance.open_items" :key="item.activity_key" :data-testid="`open-${item.activity_key}`">
          <td>{{ item.activity_name || item.activity_key }}</td>
          <td>{{ item.material_name }} <span class="muted">{{ item.material_source }}</span></td>
          <td>{{ item.distributed_quantity }}</td>
          <td>{{ item.certified_quantity }}</td>
          <td>{{ item.supplement_quantity }}</td>
          <td>{{ item.reason }}</td>
        </tr>
        <tr v-if="!acceptance.open_items.length">
          <td colspan="6" class="empty-state">没有待补收的活动回执</td>
        </tr>
      </tbody>
    </table>

    <h3 v-if="acceptance.unverified_items.length">无发放证据，不计用量</h3>
    <table v-if="acceptance.unverified_items.length" class="data-table">
      <thead>
        <tr><th>活动</th><th>资料出处</th><th>回执声称数量</th><th>计入用量</th><th>原因</th></tr>
      </thead>
      <tbody>
        <tr v-for="item in acceptance.unverified_items" :key="item.activity_key">
          <td>{{ item.activity_name || item.activity_key }}</td>
          <td>{{ item.material_name }} <span class="muted">{{ item.material_source }}</span></td>
          <td>{{ item.counter_evidence_quantity }}</td>
          <td>{{ item.usage }}</td>
          <td>{{ item.reason }}</td>
        </tr>
      </tbody>
    </table>

    <h3 v-if="acceptance.blocked_distributions.length">下架后的新发尝试（已驳回，不计用量）</h3>
    <table v-if="acceptance.blocked_distributions.length" class="data-table">
      <thead>
        <tr><th>活动</th><th>资料</th><th>数量</th><th>状态</th><th>原因</th></tr>
      </thead>
      <tbody>
        <tr v-for="item in acceptance.blocked_distributions" :key="item.id">
          <td>{{ item.activity_name || item.activity_key }}</td>
          <td>{{ item.material_name }}</td>
          <td>{{ item.quantity }}</td>
          <td>{{ item.status }}</td>
          <td>{{ item.reason }}</td>
        </tr>
      </tbody>
    </table>

    <footer class="page-foot">
      <span>年度总结受理以宣教使用归档凭据为准</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { loadEducationAcceptance, recordEducationDecision } from '@/api/backend-service'

const year = ref<number | undefined>(2026)
const errorMessage = ref('')
const acceptance = ref<any>({
  summary: {
    completed_activities: 0,
    completed_usage: 0,
    supplement_quantity: 0,
    unverified_activities: 0,
  },
  completed_items: [],
  open_items: [],
  unverified_items: [],
  blocked_distributions: [],
})

async function reload() {
  errorMessage.value = ''
  try {
    acceptance.value = await loadEducationAcceptance(year.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '宣教使用受理读取失败'
  }
}

async function decide(item: any, decision: '签认' | '交接') {
  errorMessage.value = ''
  try {
    await recordEducationDecision({
      year: year.value,
      material_id: item.material_id,
      activity_id: item.activity_id,
      activity_name: item.activity_name,
      activity_key: item.activity_key,
      decision,
    })
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '编制处理失败'
  }
}

onMounted(reload)
</script>
