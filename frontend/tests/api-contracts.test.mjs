import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test, { afterEach } from 'node:test'
import ts from 'typescript'

// Exercise the actual request functions without a browser or a cloud model.
const source = await readFile(new URL('../src/api.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
})
const api = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
)
const baseFetch = globalThis.fetch

test('admin reviews bind frozen results and revisions without trusting a supplied reviewer', async () => {
  api.installSession('review-csrf')
  const calls = []
  globalThis.fetch = async (path, options) => {
    calls.push([path, options])
    return Response.json({ revision: 1 })
  }
  await api.saveBehaviorReview('run/id', 3, 'a'.repeat(64), [
    {
      case_id: 'case-1',
      variant: 'baseline',
      result_sha256: 'b'.repeat(64),
      checks: { correct: null },
      notes: null,
      reviewer: 'forged',
    },
  ])
  assert.equal(calls[0][0], '/api/admin/evaluations/run%2Fid/review')
  assert.equal(calls[0][1].method, 'PUT')
  assert.equal(calls[0][1].headers['X-CSRF-Token'], 'review-csrf')
  assert.deepEqual(JSON.parse(calls[0][1].body), {
    expected_revision: 3,
    results_sha256: 'a'.repeat(64),
    reviews: [
      {
        case_id: 'case-1',
        variant: 'baseline',
        result_sha256: 'b'.repeat(64),
        checks: { correct: null },
        notes: '',
      },
    ],
  })
  await api.submitBehaviorReview('run-1', 4, 'a'.repeat(64))
  assert.equal(calls[1][0], '/api/admin/evaluations/run-1/submit')
  assert.deepEqual(JSON.parse(calls[1][1].body), {
    expected_revision: 4,
    results_sha256: 'a'.repeat(64),
  })
})

test('AI review submission binds the pinned packet and preserves its nonhuman export envelope', async () => {
  api.installSession('ai-review-csrf')
  const calls = []
  const packet = {
    review_method: 'ai_assisted_nonhuman',
    human_reviewed_outputs: 0,
    ai_reviewed_outputs: 40,
    reviews: [{ checks: { supported: false } }],
  }
  globalThis.fetch = async (path, options) => {
    calls.push([path, options])
    return Response.json(path.endsWith('/export') ? packet : { revision: 1 })
  }
  await api.submitAIBehaviorReview('run/id', 0, 'a'.repeat(64), 'b'.repeat(64))
  assert.equal(calls[0][0], '/api/admin/evaluations/run%2Fid/ai-review/submit')
  assert.equal(calls[0][1].method, 'POST')
  assert.equal(calls[0][1].headers['X-CSRF-Token'], 'ai-review-csrf')
  assert.deepEqual(JSON.parse(calls[0][1].body), {
    expected_revision: 0,
    results_sha256: 'a'.repeat(64),
    ai_review_sha256: 'b'.repeat(64),
  })
  assert.deepEqual(await api.exportBehaviorReview('run/id'), packet)
})

test('memory mutations bind confirmation and revision to authenticated owner routes', async () => {
  api.installSession('memory-csrf')
  const calls = []
  globalThis.fetch = async (path, options) => {
    calls.push([path, options])
    return Response.json({ revision: 2, items: [] })
  }
  await api.saveMemory('exercise', 'synthetic preference', 1, 30)
  assert.equal(calls[0][0], '/api/me/memories')
  assert.equal(calls[0][1].headers['X-CSRF-Token'], 'memory-csrf')
  assert.deepEqual(JSON.parse(calls[0][1].body), {
    kind: 'exercise',
    content: 'synthetic preference',
    expected_revision: 1,
    expires_in_days: 30,
    consent_to_store: true,
  })
  await api.forgetMemory('exercise', 2)
  assert.equal(calls[1][1].method, 'DELETE')
  assert.deepEqual(JSON.parse(calls[1][1].body), { expected_revision: 2 })
})

test('assistant stream validates a task final and preserves separate memory and analysis scopes', async () => {
  api.installSession('assistant-csrf')
  const final = {
    id: 'task-1',
    status: 'waiting_consent',
    revision: 3,
    result: { required_scopes: ['memory', 'analysis'] },
  }
  let captured
  globalThis.fetch = async (path, options) => {
    captured = [path, options]
    return new Response(
      'event: progress\ndata: {"node":"analyze_my_records","status":"completed"}\n\nevent: final\ndata: ' +
        JSON.stringify(final) +
        '\n\n',
      { headers: { 'content-type': 'text/event-stream' } },
    )
  }
  const consent = {
    accepted: true,
    notice_id: 'a'.repeat(64),
    scopes: ['question', 'memory', 'analysis'],
  }
  const events = []
  assert.deepEqual(
    await api.streamAssistantTask(
      'task-1',
      0,
      consent,
      (event) => events.push(event),
      new AbortController().signal,
    ),
    final,
  )
  assert.equal(captured[0], '/api/me/assistant/tasks/task-1/stream')
  assert.deepEqual(JSON.parse(captured[1].body), {
    expected_revision: 0,
    confirm_plan: true,
    model_consent: consent,
  })
  assert.equal(events[0].event, 'progress')
})
afterEach(() => {
  globalThis.fetch = baseFetch
  api.installSession('')
})

test('personal report download requires authenticated POST and rejects old-account binary data', async () => {
  api.installSession('test-csrf')
  let release
  globalThis.fetch = async (path, options) => {
    assert.equal(path, '/api/me/files/report-1/content')
    assert.equal(options.method, 'POST')
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.cache, 'no-store')
    assert.equal(options.headers['X-CSRF-Token'], 'test-csrf')
    return {
      ok: true,
      blob: () =>
        new Promise((resolve) => {
          release = resolve
        }),
    }
  }
  const pending = api.downloadPersonalFile('report-1')
  await new Promise((resolve) => setImmediate(resolve))
  api.installSession('another-session')
  release(new Blob(['synthetic private report']))
  await assert.rejects(pending, { name: 'AbortError' })
})

test('personal report denial never downloads an error response as a file', async () => {
  globalThis.fetch = async () => Response.json({ error: 'denied' }, { status: 404 })
  await assert.rejects(api.downloadPersonalFile('report-1'), (error) => error.status === 404)
})

function respond(t, value, status = 200) {
  const original = globalThis.fetch
  const requests = []
  globalThis.fetch = async (path, options) => {
    requests.push({ path, ...options })
    return Response.json(value, { status })
  }
  t.after(() => {
    globalThis.fetch = original
  })
  return requests
}

test('assessment sends explicit confirmation and numeric questionnaire values', async (t) => {
  const example = JSON.parse(
    await readFile(new URL('../../examples/assessment.json', import.meta.url), 'utf8'),
  )
  const requests = respond(t, { prediction: { score: 0.2 } })
  await api.assess(example.features, 'test')
  assert.equal(requests[0].path, '/api/assessment')
  assert.deepEqual(JSON.parse(requests[0].body), {
    features: example.features,
    confirmed: true,
    question: 'test',
  })
  assert.equal(Object.keys(example.features).length, 16)
  assert.equal(typeof JSON.parse(requests[0].body).features.BMI, 'number')
})

test('questionnaire consumes low/high and rejects the old minimum/maximum contract', async (t) => {
  const fields = Array.from({ length: 16 }, (_, i) => ({
    name: `f${i}`,
    low: 0,
    high: 1,
    options: [],
  }))
  respond(t, { fields })
  assert.deepEqual(await api.getFields(), fields)
  respond(t, { fields: fields.map(({ name }) => ({ name, minimum: 0, maximum: 1 })) })
  await assert.rejects(api.getFields(), /契约不一致/)
})

test('dashboard uses first-stage route, inclusive date parameters, marked and ages', async (t) => {
  const value = { totals: { marked: 4 }, ages: [] }
  const requests = respond(t, value)
  assert.deepEqual(await api.getDashboard('2026-10-01', '2026-10-02'), value)
  assert.equal(requests[0].path, '/api/dashboard?start=2026-10-01&end=2026-10-02')
  respond(t, { totals: { positive_count: 4 }, age_bands: [] })
  await assert.rejects(api.getDashboard('', ''), /契约不一致/)
})

test('question has no questionnaire unless explicitly supplied', async (t) => {
  const requests = respond(t, { status: 'demo_excerpt', answer: 'text', evidence: [] })
  await api.ask('question')
  assert.deepEqual(JSON.parse(requests[0].body), { question: 'question' })
  await api.ask('question', { BMI: 23.75 })
  assert.deepEqual(JSON.parse(requests[1].body), { question: 'question', features: { BMI: 23.75 } })
  assert.equal(requests[1].path, '/api/qa')
})

test('validation errors show field paths without echoing input data', async (t) => {
  respond(
    t,
    { detail: [{ loc: ['body', 'confirmed'], msg: 'Field required', input: 'sensitive-example' }] },
    422,
  )
  await assert.rejects(
    api.assess({}, ''),
    (error) => error.message.includes('confirmed') && !error.message.includes('sensitive-example'),
  )
})

test('HTML fallback cannot masquerade as a successful API response', async (t) => {
  const original = globalThis.fetch
  t.after(() => {
    globalThis.fetch = original
  })
  globalThis.fetch = async () => new Response('<!doctype html><html></html>')
  await assert.rejects(api.getStatus(), /未返回JSON/)
})

test('session writes use cookies, origin marker and current in-memory CSRF only', async (t) => {
  const requests = respond(t, { updated: true })
  api.installSession('memory-token-a')
  await api.updateProfile('Display Name')
  assert.equal(requests[0].method, 'PATCH')
  assert.equal(requests[0].credentials, 'same-origin')
  assert.equal(requests[0].headers['X-Requested-With'], 'diabetes-ui')
  assert.equal(requests[0].headers['X-CSRF-Token'], 'memory-token-a')
  assert.deepEqual(JSON.parse(requests[0].body), { display_name: 'Display Name' })
  await api.listHistory()
  assert.equal(requests[1].headers['X-CSRF-Token'], undefined)
})

test('saving a measurement requires both questionnaire confirmation and storage consent', async (t) => {
  const requests = respond(t, {})
  await api.saveAssessment({ BMI: 23.75 }, 'test')
  assert.equal(requests[0].path, '/api/me/assessments')
  assert.deepEqual(JSON.parse(requests[0].body), {
    features: { BMI: 23.75 },
    question: 'test',
    confirmed: true,
    consent_to_store: true,
  })
})

test('deletion uses DELETE; IDs remain inside one path segment', async (t) => {
  const requests = respond(t, {})
  await api.removeAssessment('a/b')
  await api.removeConversation('a/b')
  await api.eraseData()
  assert.deepEqual(
    requests.map((r) => [r.method, r.path]),
    [
      ['DELETE', '/api/me/assessments/a%2Fb'],
      ['DELETE', '/api/me/conversations/a%2Fb'],
      ['DELETE', '/api/me/data'],
    ],
  )
})

test('extraction sends separate external-service consent', async (t) => {
  const requests = respond(t, { status: 'unavailable' })
  await api.extractCandidate('BMI 23.75')
  assert.deepEqual(JSON.parse(requests[0].body), { text: 'BMI 23.75', consent_to_send: true })
  assert.equal(requests[0].path, '/api/me/extraction')
})

test('old private responses cannot restore data after the account changes', async () => {
  let finish
  globalThis.fetch = () =>
    new Promise((resolve) => {
      finish = resolve
    })
  api.installSession('old')
  const pending = api.listHistory()
  api.installSession('new')
  finish(Response.json({ items: [{ owner: 'old' }] }))
  await assert.rejects(pending, { name: 'AbortError' })
})

test('account changes during response-body parsing also invalidate private data', async () => {
  let finish
  let started
  const parsing = new Promise((resolve) => {
    started = resolve
  })
  globalThis.fetch = async () => ({
    status: 200,
    ok: true,
    json: () => {
      started()
      return new Promise((resolve) => {
        finish = resolve
      })
    },
  })
  api.installSession('old')
  const pending = api.listHistory()
  await parsing
  api.installSession('new')
  finish({ items: [{ owner: 'old' }] })
  await assert.rejects(pending, { name: 'AbortError' })
})

test('guest restoration is quiet; an expired authenticated session triggers clearing', async (t) => {
  const original = globalThis.window
  const events = new EventTarget()
  globalThis.window = events
  t.after(() => {
    if (original === undefined) delete globalThis.window
    else globalThis.window = original
  })
  let expired = 0
  events.addEventListener('identity-expired', () => {
    expired++
  })
  respond(t, { error: 'login required' }, 401)
  assert.equal(await api.currentUser(), null)
  assert.equal(expired, 0)
  api.installSession('old-token')
  await assert.rejects(api.listHistory(), (error) => error.status === 401)
  assert.equal(expired, 1)
})

test('knowledge uploads preserve FormData and let the browser generate its boundary', async (t) => {
  const requests = respond(t, { status: 'queued' })
  api.installSession('upload-session')
  const body = new FormData()
  body.append('title', 'synthetic')
  body.append('file', new Blob(['synthetic content']), 'fixture.txt')
  await api.request('/api/knowledge/admin/import', body)
  assert.equal(requests[0].body, body)
  assert.equal(requests[0].headers['Content-Type'], undefined)
  assert.equal(requests[0].headers['X-CSRF-Token'], 'upload-session')
})

test('advanced requests accept the tutorial method argument and an empty 204 response', async (t) => {
  const original = globalThis.fetch
  t.after(() => {
    globalThis.fetch = original
  })
  let method
  globalThis.fetch = async (_path, options) => {
    method = options.method
    return new Response(null, { status: 204 })
  }
  assert.equal(
    await api.request('/api/knowledge/admin/tasks/id/resume', undefined, 'POST'),
    undefined,
  )
  assert.equal(method, 'POST')
})

test('analyst and reviewer responses are invalidated on account changes', async () => {
  let finish
  globalThis.fetch = () =>
    new Promise((resolve) => {
      finish = resolve
    })
  api.installSession('analyst-a')
  const pending = api.request('/api/analytics/catalog', {})
  api.installSession('reviewer-b')
  finish(Response.json({ source: { private: true } }))
  await assert.rejects(pending, { name: 'AbortError' })
})

const importRulesSource = await readFile(
  new URL('../src/knowledgeImport.ts', import.meta.url),
  'utf8',
)
const importRulesOutput = ts.transpileModule(importRulesSource, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const importRules = await import(
  `data:text/javascript;base64,${Buffer.from(importRulesOutput).toString('base64')}`
)

test('knowledge publication requires each review acknowledgement, a note and no blockers', () => {
  const checks = importRules.emptyReview()
  assert.equal(importRules.canPublish('draft', [], checks, 'checked'), false)
  for (const key of Object.keys(checks)) {
    checks[key] = true
  }
  assert.equal(importRules.canPublish('draft', ['missing image'], checks, 'checked'), false)
  assert.equal(importRules.canPublish('published', [], checks, 'checked'), false)
  assert.equal(importRules.canPublish('draft', [], checks, '  '), false)
  assert.equal(importRules.canPublish('draft', [], {}, 'checked'), false)
  assert.equal(importRules.canPublish('draft', [], checks, 'checked'), true)
  for (const key of Object.keys(checks)) {
    assert.equal(importRules.canPublish('draft', [], { ...checks, [key]: false }, 'checked'), false)
  }
})

test('knowledge publication sends the complete audit contract and resets for another version', async (t) => {
  const checks = Object.fromEntries(
    Object.keys(importRules.emptyReview()).map((key) => [key, true]),
  )
  const requests = respond(t, {})
  const payload = importRules.reviewPayload(
    'draft',
    [],
    checks,
    '  Original text and images checked.  ',
  )
  await api.request('/api/knowledge/admin/versions/version-id/publish', payload)
  assert.deepEqual(JSON.parse(requests[0].body), {
    source_checked: true,
    content_checked: true,
    assets_checked: true,
    retrieval_checked: true,
    warnings_acknowledged: true,
    note: 'Original text and images checked.',
  })
  assert.throws(() => importRules.reviewPayload('draft', ['blocked'], checks, 'checked'), /阻断/)
  assert.deepEqual(Object.values(importRules.emptyReview()), [false, false, false, false, false])
})

test('knowledge polling stops at remote waits and failures; lexical indexing is not a semantic success', () => {
  assert.equal(importRules.taskNeedsPolling('queued'), true)
  assert.equal(importRules.taskNeedsPolling('running'), true)
  for (const status of ['completed', 'failed', 'waiting_remote', 'interrupted']) {
    assert.equal(importRules.taskNeedsPolling(status), false)
  }
  assert.match(importRules.indexModeLabel('lexical'), /未生成语义向量/)
  assert.match(importRules.indexModeLabel('bge_m3_hybrid'), /双向量/)
  assert.match(importRules.indexModeLabel(undefined), /未记录/)
})

test('health SSE preserves split UTF-8 and CRLF frames, authenticates and receives a checked final', async () => {
  const final = { status: 'available', answer: '合成中文回答。', evidence: [] }
  const raw =
    'event: ready\r\ndata: {}\r\n\r\nevent: delta\r\ndata: {"text":"合成中文"}\r\n\r\nevent: final\r\ndata: ' +
    JSON.stringify(final) +
    '\r\n\r\n'
  const bytes = new TextEncoder().encode(raw)
  let recorded
  globalThis.fetch = async (path, options) => {
    recorded = { path, ...options }
    return new Response(
      new ReadableStream({
        start(controller) {
          for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
          controller.close()
        },
      }),
      { headers: { 'Content-Type': 'text/event-stream' } },
    )
  }
  api.installSession('test-csrf')
  const events = []
  const value = await api.streamQuestion(
    '/api/me/conversations/test/messages/stream',
    { question: 'BMI是什么', use_web: false },
    (event) => events.push(event),
    new AbortController().signal,
  )
  assert.deepEqual(value, final)
  assert.equal(events[1].data.text, '合成中文')
  assert.equal(recorded.headers['X-CSRF-Token'], 'test-csrf')
})

test('health SSE rejects an incomplete stream and never retries the POST', async () => {
  let requests = 0
  globalThis.fetch = async () => {
    requests++
    return new Response('event: delta\ndata: {"text":"未完成"}\n\n', {
      headers: { 'Content-Type': 'text/event-stream' },
    })
  }
  await assert.rejects(
    api.streamQuestion(
      '/api/qa/stream',
      { question: 'BMI是什么', use_web: false },
      () => {},
      new AbortController().signal,
    ),
    /中断/,
  )
  assert.equal(requests, 1)
})

test('model transmission is opt-in and independent of storage consent', async (t) => {
  const requests = respond(t, { prediction: { score: 0.2 } })
  const consent = { accepted: true, notice_id: 'a'.repeat(64), scopes: ['question', 'assessment'] }
  await api.saveAssessment({ BMI: 23 }, 'synthetic')
  assert.equal('model_consent' in JSON.parse(requests[0].body), false)
  await api.assess({ BMI: 23 }, 'synthetic', undefined, consent)
  assert.deepEqual(JSON.parse(requests[1].body).model_consent, consent)
  await api.saveAssessment({ BMI: 23 }, 'synthetic', consent)
  assert.equal(JSON.parse(requests[2].body).consent_to_store, true)
  assert.deepEqual(JSON.parse(requests[2].body).model_consent, consent)
  await api.ask('synthetic', undefined, undefined, consent)
  assert.deepEqual(JSON.parse(requests[3].body).model_consent, consent)
  await api.sendTurn('synthetic-id', 'synthetic', undefined, consent)
  assert.deepEqual(JSON.parse(requests[4].body).model_consent, consent)
})

test('SSE consent refusal surfaces backend reason and never retries', async () => {
  let calls = 0
  globalThis.fetch = async () => {
    calls++
    return Response.json({ error: '请单独确认本次模型外发授权' }, { status: 403 })
  }
  await assert.rejects(
    api.streamQuestion(
      '/api/qa/stream',
      { question: 'synthetic', use_web: false },
      () => {},
      new AbortController().signal,
    ),
    /外发授权/,
  )
  assert.equal(calls, 1)
})

test('personal analytics uses owner routes and keeps planning separate from execution', async (t) => {
  api.installSession('personal-analysis-csrf')
  const requests = respond(t, { status: 'planned' })
  const plan = {
    action: 'trend',
    metric: 'BMI',
    start: '2026-10-01',
    end: '2026-10-29',
    group_by: 'week',
  }
  await api.getPersonalAnalyticsCatalog()
  await api.planPersonalAnalysis('最近一个月BMI趋势')
  await api.queryPersonalAnalysis(plan)
  assert.equal(requests[0].path, '/api/me/analytics/catalog')
  assert.equal(requests[0].method, 'GET')
  assert.equal(requests[1].path, '/api/me/analytics/plan')
  assert.deepEqual(JSON.parse(requests[1].body), { question: '最近一个月BMI趋势' })
  assert.equal(requests[2].path, '/api/me/analytics/query')
  assert.deepEqual(JSON.parse(requests[2].body), { plan })
  assert.equal(requests[2].headers['X-CSRF-Token'], 'personal-analysis-csrf')
  assert.equal('user_id' in JSON.parse(requests[2].body), false)
  assert.equal('model_consent' in JSON.parse(requests[2].body), false)
})

test('personal statistics cannot be restored after an account switch', async () => {
  api.installSession('alice')
  let release
  globalThis.fetch = async () =>
    new Promise((resolve) => {
      release = resolve
    })
  const pending = api.queryPersonalAnalysis({
    action: 'summary',
    metric: 'BMI',
    start: '2026-10-01',
    end: '2026-10-29',
    group_by: 'day',
  })
  api.installSession('bob')
  release(Response.json({ status: 'completed', summary: 'synthetic private result' }))
  await assert.rejects(pending, { name: 'AbortError' })
})
