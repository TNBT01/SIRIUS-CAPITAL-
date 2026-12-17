import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import * as ts from 'typescript'

const source = await readFile(new URL('../src/variantLabel.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
})
const { variantLabel } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)

test('nullable or missing variants render as unavailable without throwing', () => {
  assert.equal(variantLabel(null), 'Variant unavailable')
  assert.equal(variantLabel(undefined), 'Variant unavailable')
})

test('known and unknown variants keep their readable labels', () => {
  assert.equal(variantLabel('horizontal_resistance'), 'Horizontal resistance')
  assert.equal(variantLabel('legacy_variant'), 'legacy variant')
})
