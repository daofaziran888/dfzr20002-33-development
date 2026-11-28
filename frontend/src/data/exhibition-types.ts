/** 会展引擎专用类型 */

export interface EventRecord {
  id: number
  timestamp: number
  module: string
  entry_id: number
  action: string
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
  extra: Record<string, unknown>
}

export interface SafetyStatus {
  ok: boolean
  reason: string
  total_inspections: number
  failed_inspections: Record<string, unknown>[]
}

export interface ElectricalQuota {
  booth_no: string
  design_load: number
  total_circuit_power: number
  over_draw: number
  circuits: Record<string, unknown>[]
}

export interface ExhibitionHistory {
  booth_no: string
  booth: Record<string, unknown> | null
  design: Record<string, unknown> | null
  events: EventRecord[]
  event_count: number
  current_safety: SafetyStatus
  current_electrical: { ok: boolean; reason: string; quota: ElectricalQuota }
  schedule_conflicts: Record<string, unknown>[]
}

export interface QuotaItem {
  venue: string
  venue_id: number
  ok: boolean
  reason: string
  quota: Record<string, unknown>
}

export interface PowerQuotaItem {
  ok: boolean
  reason: string
  quota: ElectricalQuota
}

export interface ScheduleConflict {
  transport_id: number
  exhibit: string
  arrival: string
  schedule_id: number
  event: string
  setup_start: string
  conflict: string
}

export interface QuotaSummary {
  area_quotas: QuotaItem[]
  power_quotas: PowerQuotaItem[]
  schedule_conflicts: ScheduleConflict[]
  schedule_conflict_count: number
  dag_cycle: string[] | null
  dag_ok: boolean
  overall_ok: boolean
}

export interface DAGStatus {
  cycle: string[] | null
  has_cycle: boolean
  topological_order: string[]
  node_count: number
}

export interface HandoverResult {
  ok: boolean
  reason: string
  handover?: Record<string, unknown>
  validation?: Record<string, unknown>
}

/** 试灯许可与回路安排 */

export interface LightAssignment {
  light_point: string
  source: string
  source_id: string
  source_entry_id: number
  distribution_point: string
  slots: number
}

export interface TestLightCapability {
  ok: boolean
  capable: boolean
  reason: string
  requested_type?: string
  required_points: number
  available_points: number
  assignments: LightAssignment[]
  assignments_by_point?: Record<string, LightAssignment>
}

export interface TestLightAvailability {
  booth_no: string
  light_points: string[]
  single_test: TestLightCapability
  joint_test: TestLightCapability
  available_work: string[]
}

export interface TemporaryTestRecord {
  permit_no: string
  id: number
  test_type: string
  circuit_no: string
  status: string
  adoption_status: string
  invalid_reason: string
}

export interface TemporaryCircuitTraceItem {
  circuit_no: string
  status: string
  distribution_point: string
  replaced_by: string
  capacity: number
}

export interface TemporaryTestLightTrace {
  ok: boolean
  booth_no: string
  temporary_circuits: TemporaryCircuitTraceItem[]
  temporary_test_light_records: TemporaryTestRecord[]
  invalid_circuit_permits: TemporaryTestRecord[]
}

export interface JointPermitTrace {
  ok: boolean
  permit: Record<string, unknown>
  linked_temporary_test: Record<string, unknown> | null
  temporary_test_light_records: TemporaryTestRecord[]
  invalid_circuit_permits: TemporaryTestRecord[]
}
