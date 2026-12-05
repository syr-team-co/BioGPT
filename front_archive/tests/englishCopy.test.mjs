// Source-level guard: display strings, JSX and template text must be English.
// Regex literals are intentionally excluded: Chinese input remains supported.
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import ts from 'typescript';
const root = path.resolve('src');
const walk = dir => fs.readdirSync(dir, {withFileTypes:true}).flatMap(entry =>
  entry.isDirectory() ? walk(path.join(dir, entry.name)) : /\.[jt]sx?$/.test(entry.name) ? [path.join(dir, entry.name)] : []);
const errors = [];
for (const file of walk(root)) {
  const source = fs.readFileSync(file, 'utf8');
  const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
  const visit = node => {
    if ([ts.SyntaxKind.StringLiteral, ts.SyntaxKind.JsxText, ts.SyntaxKind.NoSubstitutionTemplateLiteral,
      ts.SyntaxKind.TemplateHead, ts.SyntaxKind.TemplateMiddle, ts.SyntaxKind.TemplateTail].includes(node.kind)
        && /[\p{Script=Han}：；。，、（）]/u.test(node.text)) {
      errors.push(`${path.relative(root, file)}:${ast.getLineAndCharacterOfPosition(node.getStart(ast)).line + 1}: ${node.text.trim()}`);
    }
    ts.forEachChild(node, visit);
  };
  visit(ast);
}
assert.deepEqual(errors, [], 'Non-English application copy');
assert.match(fs.readFileSync('index.html', 'utf8'), /<html lang="en">/);
assert.match(fs.readFileSync('src/App.tsx', 'utf8'), /ConfigProvider locale=\{enUS\}/);
console.log('English frontend copy audit passed');
