<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>试灯编排</h2>
        <p class="page-desc">
          按灯光点位与回路安排核对现场此刻可办理的试灯：单灯实测与联调验收分别给出结论。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="refresh-test-light" type="button" @click="refresh">
          刷新可办情况
        </button>
      </div>
    </header>

    <form class="filter-bar" @submit.prevent="refresh">
      <label class="filter-item">
        <span>展位编号</span>
        <input v-model="boothNo" data-testid="test-light-booth" placeholder="如 BOOT-A01" />
      </label>
      <button class="btn" data-testid="query-test-light" type="submit">核对现场</button>
    </form>

    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>

    <div v-if="availability" class="tl-grid">
      <article
        v-for="item in workItems"
        :key="item.key"
        class="info-card"
        :data-testid="`capability-${item.key}`"
        :class="item.capability.ok ? 'capability-ok' : 'capability-warn'"
      >
        <h4>{{ item.label }}</h4>
        <p :class="item.capability.ok ? 'text-success' : 'text-danger'">
          {{ item.capability.ok ? '此时可办理' : '此时不可办理' }}
        </p>
        <p class="reason">{{ item.capability.reason }}</p>
        <dl>
          <div><dt>需要灯位</dt><dd>{{ item.capability.required_points }} 盏</dd></div>
          <div><dt>可接灯位</dt><dd>{{ item.capability.available_points }} 个</dd></div>
        </dl>
        <table v-if="item.capability.assignments?.length" class="data-table">
          <thead>
            <tr><th>灯位</th><th>接线来源</th><th>回路/回路单</th><th>配电点位</th></tr>
          </thead>
          <tbody>
            <tr v-for="assignment in item.capability.assignments" :key="assignment.light_point">
              <td>{{ assignment.light_point }}</td>
              <td>{{ assignment.source }}</td>
              <td>{{ assignment.source_id }}</td>
              <td>{{ assignment.distribution_point }}</td>
            </tr>
          </tbody>
        </table>
      </article>
    </div>

    <section v-if="temporaryTrace" class="info-card">
      <h4>临时回路与临时试灯记录</h4>
      <div v-if="temporaryTrace.temporary_circuits?.length">
        <article
          v-for="circuit in temporaryTrace.temporary_circuits"
          :key="circuit.circuit_no"
          class="trace-line"
        >
          <strong>{{ circuit.circuit_no }}</strong>
          <span>状态：{{ circuit.status }}</span>
          <span>配电点位：{{ circuit.distribution_point || '—' }}</span>
          <span v-if="circuit.replaced_by" class="text-danger">
            已由固定回路 {{ circuit.replaced_by }} 替代
          </span>
        </article>
      </div>
      <p v-else class="empty-state">该展位暂无临时回路单</p>

      <h5>临时试灯记录</h5>
      <table class="data-table" data-testid="temporary-test-records">
        <thead>
          <tr><th>许可编号</th><th>试灯类型</th><th>回路单</th><th>状态</th><th>采用状态</th><th>失效原因</th></tr>
        </thead>
        <tbody>
          <tr v-for="record in temporaryTrace.temporary_test_light_records" :key="record.permit_no">
            <td>{{ record.permit_no }}</td>
            <td>{{ record.test_type }}</td>
            <td>{{ record.circuit_no }}</td>
            <td>{{ record.status }}</td>
            <td>{{ record.adoption_status }}</td>
            <td class="text-danger">{{ record.invalid_reason || '—' }}</td>
          </tr>
          <tr v-if="!temporaryTrace.temporary_test_light_records?.length">
            <td colspan="6" class="empty-state">暂无临时试灯记录</td>
          </tr>
        </tbody>
      </table>

      <h5>已失效的回路许可</h5>
      <table class="data-table" data-testid="invalid-circuit-permits">
        <thead>
          <tr><th>许可编号</th><th>回路单</th><th>状态</th><th>失效原因</th></tr>
        </thead>
        <tbody>
          <tr v-for="record in temporaryTrace.invalid_circuit_permits" :key="record.permit_no">
            <td>{{ record.permit_no }}</td>
            <td>{{ record.circuit_no }}</td>
            <td>{{ record.status }}</td>
            <td class="text-danger">{{ record.invalid_reason || '—' }}</td>
          </tr>
          <tr v-if="!temporaryTrace.invalid_circuit_permits?.length">
            <td colspan="4" class="empty-state">暂无已失效的回路许可</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="info-card">
      <h4>联调单关联查询</h4>
      <form class="filter-bar" @submit.prevent="queryJointTrace">
        <label class="filter-item">
          <span>联调许可 ID</span>
          <input v-model="jointPermitId" data-testid="joint-permit-id" placeholder="如 1" />
        </label>
        <button class="btn" data-testid="query-joint-trace" type="submit">查询关联</button>
      </form>
      <div v-if="jointTrace" data-testid="joint-trace-result">
        <p>
          联调单：{{ jointTrace.permit?.['许可编号'] }}（{{ jointTrace.permit?.['展位编号'] }}）
          · 采用状态：{{ jointTrace.permit?.['采用状态'] }}
        </p>
        <p v-if="jointTrace.linked_temporary_test">
          关联临时试灯：{{ jointTrace.linked_temporary_test['许可编号'] }}
          （{{ jointTrace.linked_temporary_test['试灯类型'] }}）
        </p>
        <p v-else class="empty-state">尚未关联临时试灯记录</p>
        <p>
          临时试灯记录 {{ jointTrace.temporary_test_light_records?.length || 0 }} 条，
          已失效回路许可 {{ jointTrace.invalid_circuit_permits?.length || 0 }} 条。
        </p>
      </div>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  fetchTestLightAvailability,
  fetchTemporaryTestTrace,
  fetchJointPermitTrace,
} from '@/api/exhibition-client'
import type {
  JointPermitTrace,
  TemporaryTestLightTrace,
  TestLightAvailability,
} from '@/data/exhibition-types'

const boothNo = ref('BOOT-A01')
const availability = ref<TestLightAvailability | null>(null)
const temporaryTrace = ref<TemporaryTestLightTrace | null>(null)
const jointPermitId = ref('1')
const jointTrace = ref<JointPermitTrace | null>(null)
const errorMessage = ref('')

const workItems = computed(() => {
  if (!availability.value) return []
  return [
    { key: 'single', label: '单灯实测', capability: availability.value.single_test },
    { key: 'joint', label: '联调验收', capability: availability.value.joint_test },
  ]
})

async function refresh() {
  errorMessage.value = ''
  try {
    const [available, trace] = await Promise.all([
      fetchTestLightAvailability(boothNo.value),
      fetchTemporaryTestTrace(boothNo.value),
    ])
    availability.value = available
    temporaryTrace.value = trace
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '试灯情况读取失败'
  }
}

async function queryJointTrace() {
  errorMessage.value = ''
  try {
    jointTrace.value = await fetchJointPermitTrace(Number(jointPermitId.value))
  } catch (error) {
    jointTrace.value = null
    errorMessage.value = error instanceof Error ? error.message : '联调单关联查询失败'
  }
}

onMounted(refresh)
</script>

<style scoped>
.tl-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px; }
.info-card { background: #f8f9fa; border-radius: 8px; padding: 16px; margin-bottom: 16px; }
.info-card h4 { margin: 0 0 8px; color: #333; }
.info-card h5 { margin: 12px 0 6px; color: #555; }
.capability-ok { border-left: 4px solid #52c41a; }
.capability-warn { border-left: 4px solid #fa8c16; }
.reason { font-size: 13px; color: #555; }
.info-card dl { display: flex; gap: 24px; margin: 0 0 8px; }
.info-card dt { font-size: 12px; color: #999; }
.info-card dd { margin: 0; font-size: 14px; }
.trace-line { display: flex; gap: 16px; flex-wrap: wrap; font-size: 13px; padding: 6px 0; }
.text-success { color: #52c41a; }
.text-danger { color: #f5222d; }
</style>
