// src/lib/advisory/__tests__/concurrency-binding.test.ts
// Step 2 of the Advisory Debate QA build spec
// (docs/audit-reports/advisory-debate-qa-spec-2026-06-22.md) — the BINDING half.
//
// Why this file exists, separately from concurrency.test.ts:
// concurrency.test.ts proves `allSettledWithConcurrency` honours whatever cap it
// is handed. It never asserts the cap the debate engine actually passes, because
// FIRM_CONCURRENCY is module-private. That left the spec's "cap 1-2" requirement
// unguarded: raising FIRM_CONCURRENCY to 4 — reinstating the round-1 429 storm
// Step 2 exists to prevent — kept the whole advisory suite green (mutation run,
// 09/09/2026). This file closes that gap by measuring real overlap through
// runDebate, so the constant is bound by a test rather than by a comment.
import { vi, describe, it, expect, beforeEach } from 'vitest'

// ---------------------------------------------------------------------------
// Mocks — declared before SUT import
// ---------------------------------------------------------------------------

const mockFrom = vi.fn()
vi.mock('@/lib/supabase/service', () => ({
  createServiceClient: () => ({ from: mockFrom }),
}))

const mockCallFirmAgent = vi.fn()
const mockCallJudgeAgent = vi.fn()
vi.mock('@/lib/advisory/agents', () => ({
  getFirmAgentConfigs: () => ({
    tax_strategy: {}, grants_incentives: {}, cashflow_optimisation: {}, compliance: {},
  }),
  buildFirmUserMessage: () => 'firm-msg',
  callFirmAgent: (...a: unknown[]) => mockCallFirmAgent(...a),
  buildJudgeUserMessage: () => 'judge-msg',
  callJudgeAgent: (...a: unknown[]) => mockCallJudgeAgent(...a),
}))

vi.mock('@/lib/advisory/evidence-extractor', () => ({ extractCitations: () => [] }))
vi.mock('@/lib/notifications', () => ({ notify: vi.fn().mockResolvedValue(undefined) }))
vi.mock('@/lib/advisory/session-memory', () => ({
  recallAdvisoryContext: vi.fn().mockResolvedValue(''),
  storeAdvisoryOutcome: vi.fn().mockResolvedValue(undefined),
}))

import { runDebate } from '../debate-engine'
import { FIRM_KEYS } from '../types'
import type { DebateEvent, FirmKey } from '../types'

// The ceiling the spec fixes for Step 2: "concurrency cap 1-2". A change that
// raises the engine past this must fail here rather than ship silently.
const SPEC_MAX_FIRM_CONCURRENCY = 2

function setupMocks() {
  mockFrom.mockImplementation((table: string) => {
    if (table === 'advisory_cases') {
      return {
        select: vi.fn().mockReturnThis(),
        eq: vi.fn().mockReturnThis(),
        single: vi.fn().mockResolvedValue({
          data: {
            id: 'case-1',
            founder_id: 'founder-1',
            title: 'Test Case',
            scenario: 'Scenario text',
            financial_context: {
              businessKey: 'synthex', businessName: 'Synthex', snapshotDate: '09/09/2026',
            },
            status: 'draft',
          },
          error: null,
        }),
        update: vi.fn(() => ({ eq: vi.fn().mockResolvedValue({ error: null }) })),
      }
    }
    if (table === 'advisory_proposals') {
      return {
        insert: vi.fn((row: { firm_key: FirmKey }) => ({
          select: vi.fn().mockReturnThis(),
          single: vi.fn().mockResolvedValue({
            data: { id: `prop-${row.firm_key}` }, error: null,
          }),
        })),
      }
    }
    if (table === 'advisory_judge_scores') {
      return { insert: vi.fn().mockResolvedValue({ error: null }) }
    }
    if (table === 'approval_queue') {
      return {
        insert: vi.fn().mockReturnValue({
          select: vi.fn().mockReturnThis(),
          single: vi.fn().mockResolvedValue({ data: { id: 'queue-1' }, error: null }),
        }),
      }
    }
    return { insert: vi.fn().mockResolvedValue({ error: null }) }
  })
}

describe('runDebate — firm concurrency is actually bounded (Step 2 / F1)', () => {
  let inFlight = 0
  let maxInFlight = 0
  let totalFirmCalls = 0

  beforeEach(() => {
    vi.clearAllMocks()
    inFlight = 0
    maxInFlight = 0
    totalFirmCalls = 0
    setupMocks()

    // Each firm call holds the slot open across a macrotask, so genuine overlap
    // is observable. If the engine fires all four at once, maxInFlight hits 4.
    mockCallFirmAgent.mockImplementation(async () => {
      inFlight++
      totalFirmCalls++
      maxInFlight = Math.max(maxInFlight, inFlight)
      await new Promise(resolve => setTimeout(resolve, 0))
      inFlight--
      return {
        proposal: {
          summary: 'A solid plan', strategies: [], confidenceScore: 80,
          riskFlags: [], auditTriggers: [],
        },
        rawContent: 'raw', inputTokens: 10, outputTokens: 20, model: 'test-model',
      }
    })

    mockCallJudgeAgent.mockImplementation(async () => ({
      scores: {
        scores: [{
          firmKey: 'tax_strategy', legality: 90, complianceRisk: 80,
          financialOutcome: 70, documentation: 60, ethics: 50,
          weightedTotal: 80, rationale: 'r', riskFlags: [], auditTriggers: [],
        }],
        winner: 'tax_strategy' as FirmKey,
        summary: 'The Tax Strategy firm wins.',
      },
    }))
  })

  async function drain(): Promise<DebateEvent[]> {
    const events: DebateEvent[] = []
    for await (const e of runDebate('case-1', 'founder-1')) events.push(e)
    return events
  }

  it('never runs more than the spec cap of firms at once', async () => {
    await drain()

    expect(maxInFlight).toBeGreaterThan(0)
    expect(maxInFlight).toBeLessThanOrEqual(SPEC_MAX_FIRM_CONCURRENCY)
  })

  it('still runs every firm in every round despite the cap', async () => {
    const events = await drain()

    // 4 firms x 5 rounds — throttling must not drop a firm.
    expect(totalFirmCalls).toBe(FIRM_KEYS.length * 5)
    expect(events.some(e => e.event === 'firm_dropped')).toBe(false)
  })

  it('fans out beyond a single firm (the cap throttles, it does not serialise to 1)', async () => {
    await drain()

    // Guards the opposite regression: collapsing to sequential calls would make
    // a 5-round debate needlessly slow. The spec allows 1-2; the engine uses 2.
    expect(maxInFlight).toBeGreaterThanOrEqual(2)
  })
})
