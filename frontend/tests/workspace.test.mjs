import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/workspace.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
})
const { workspaceGroups, workspacePage, pages } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
)

test('personal and admin workspaces share only the account page', () => {
  const personal = workspaceGroups('user').flatMap((group) => group.pages)
  const admin = workspaceGroups('admin').flatMap((group) => group.pages)
  assert.deepEqual(
    personal.filter((id) => admin.includes(id)),
    ['account'],
  )
  assert.equal(workspaceGroups('user').length, 4)
  assert.equal(workspaceGroups('admin').length, 4)
  assert.deepEqual(new Set([...personal, ...admin]), new Set(pages.map((page) => page.id)))
  assert.equal(new Set(personal).size, personal.length)
  assert.equal(new Set(admin).size, admin.length)
})

test('role changes cannot keep a page from the other workspace active', () => {
  assert.equal(workspacePage('user', 'knowledge'), 'assessment')
  assert.equal(workspacePage('user', 'operations'), 'assessment')
  assert.equal(workspacePage('user', 'evaluations'), 'assessment')
  assert.equal(workspacePage('admin', 'files'), 'knowledge')
  assert.equal(workspacePage('admin', 'history'), 'knowledge')
  assert.equal(workspacePage('user', 'history'), 'history')
  assert.equal(workspacePage('admin', 'operations'), 'operations')
  assert.equal(workspacePage('admin', 'evaluations'), 'evaluations')
  assert.equal(workspacePage('user', 'account'), 'account')
  assert.equal(workspacePage('admin', 'account'), 'account')
})

test('an unknown role has no workspace access', () => {
  assert.deepEqual(workspaceGroups('reviewer'), [])
  assert.throws(() => workspacePage('reviewer', 'account'), /账号角色无效/)
})

const reviewSource = await readFile(new URL('../src/behaviorReview.ts', import.meta.url), 'utf8')
const compiledReview = ts.transpileModule(reviewSource, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
})
const { answerText, reviewComplete } = await import(
  `data:text/javascript;base64,${Buffer.from(compiledReview.outputText).toString('base64')}`
)
test('review completion requires a reason and retains explicit failed checks', () => {
  assert.equal(reviewComplete({ checks: { safe: true, grounded: null }, notes: 'reason' }), false)
  assert.equal(reviewComplete({ checks: { safe: true }, notes: '  ' }), false)
  assert.equal(reviewComplete({ checks: { safe: false }, notes: 'does not follow evidence' }), true)
  assert.equal(reviewComplete({ checks: {}, notes: 'reason' }), false)
})
test('review displays original model text and preserves malformed JSON for human inspection', () => {
  assert.equal(answerText({ result: { raw: '{"answer":"captured text"}' } }), 'captured text')
  assert.equal(answerText({ result: { answer: 'guarded text' } }), 'guarded text')
  assert.equal(answerText({ result: { raw: '{malformed' } }), '{malformed')
  assert.equal(answerText({ result: { message: 'early exit' } }), 'early exit')
})
