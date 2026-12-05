import React from 'react';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';
import { message } from 'antd';
import { workspaceFilePath, copyPathToClipboard } from '../src/pages/BioLab/WorkspaceFilePath';
import CopyPathButton from '../src/pages/BioLab/components/CopyPathButton';
import ExecutionActionCard, { buildOutputTree, OutputDirectoryBranch, OutputFileRow } from '../src/pages/BioLab/components/ExecutionActionCard';
import TaskInputTree from '../src/pages/BioLab/components/TaskInputTree';

const mount = '/workspace/project_data';
const project = '/app/files/Bladder_scRNA';
const root = 'outputs/T032_中文报告';
const file = `${root}/figures/sub dir/图 1.pdf`;
for (const [value, base, expected] of [
  [file, project, `${mount}/${file}`],
  [`${mount}/${file}`, project, `${mount}/${file}`],
  [`${project}/${file}`, project, `${mount}/${file}`],
  [root + '/', project, `${mount}/${root}`],
  ['outputs/T032/revisions/v2/runs/001/figures/test.pdf', project, `${mount}/outputs/T032/revisions/v2/runs/001/figures/test.pdf`],
  ['outputs/T032/.work/p2/a1/plots/test.pdf', project, `${mount}/outputs/T032/.work/p2/a1/plots/test.pdf`],
  ['D:\\data\\Project\\outputs\\图.pdf', 'D:\\data\\Project', `${mount}/outputs/图.pdf`],
  ['d:\\DATA\\Project\\outputs\\图.pdf', 'D:\\data\\Project', `${mount}/outputs/图.pdf`],
  ['/app/files/Bladder_scRNA-other/fig.pdf', project, '/app/files/Bladder_scRNA-other/fig.pdf'],
  ['/workspace/skills/figure/SKILL.md', project, '/workspace/skills/figure/SKILL.md'],
  ['D:\\other\\fig.pdf', project, 'D:/other/fig.pdf'],
  [project, project, mount],
  [mount + '/', project, mount],
  ['', project, mount],
  ['././data/file.csv', project, `${mount}/data/file.csv`],
]) assert.equal(workspaceFilePath(value, base), expected, value);

const tree = buildOutputTree(['figures', 'figures/sub dir', 'tables'], [{path: file, relative_path: 'figures/sub dir/图 1.pdf'}], root);
const props = { onOpen: () => {}, previewEnabled: true, rootPath: root, projectPath: project };
const html = renderToStaticMarkup(<>{tree.directories.map(node => <OutputDirectoryBranch key={node.path} node={node} {...props} />)}</>);
for (const path of [`${root}/figures`, `${root}/figures/sub dir`, file, `${root}/tables`]) {
  assert.ok(html.includes(`aria-label="Copy path: ${mount}/${path}"`), path);
}
assert.equal((html.match(/aria-label="Copy path:/g) || []).length, 4, 'Every directory and file has one copy action');
assert.doesNotMatch(html, /<button\b[^>]*>(?:(?!<\/button>)[\s\S])*<button\b/, 'No nested buttons');
const disabled = renderToStaticMarkup(<OutputFileRow file={{path: file}} {...props} previewEnabled={false} />);
assert.match(disabled, /disabled=""/, 'Preview may be disabled');
assert.doesNotMatch(disabled.match(/<button[^>]*aria-label="Copy path:[^>]*>/)?.[0] || '', /disabled/, 'Copy remains usable without preview');
const input = renderToStaticMarkup(<TaskInputTree paths={[`${root}/figures`]} projectPath={project} />);
assert.ok(input.includes(`aria-label="Copy path: ${mount}/${root}"`), 'Input tree also supports copy');
const unavailable = renderToStaticMarkup(<TaskInputTree paths={['a task description']} projectPath={project} />);
assert.doesNotMatch(unavailable, /Copy path:/, 'Do not turn prose into fictitious file paths');
const card = renderToStaticMarkup(<ExecutionActionCard currentFolder={project} action={{
  action_id:'copy-test', title:'Test', task_no:'T032', status:'completed', instruction:'Test',
  inputs:[], expected_outputs:[], output_files:[file], completion_criteria:[], risk_level:'standard',
  output_dir:root, version:1,
}} />);
assert.ok(card.includes(`aria-label="Copy path: ${mount}/${root}"`), 'Output root folder has a copy action');

export const complete = (async () => {
  const navigatorDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const documentDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const setNavigator = (value: unknown) => Object.defineProperty(globalThis, 'navigator', {value, configurable:true});
  const messages: string[] = [];
  const success = message.success, error = message.error;
  message.success = ((text: string) => { messages.push(text); }) as typeof message.success;
  message.error = ((text: string) => { messages.push(text); }) as typeof message.error;
  try {
    let copied = '', prevented = false, stopped = false;
    setNavigator({clipboard: {writeText: async (text: string) => { copied = text; }}});
    const button = CopyPathButton({path:`${mount}/${file}`});
    await button.props.onClick({preventDefault:() => {prevented=true;}, stopPropagation:() => {stopped=true;}});
    assert.equal(copied, `${mount}/${file}`);
    assert.ok(prevented && stopped, 'Copy does not expand folders or open preview');
    assert.equal(messages.pop(), 'Path copied');
    for (const eventName of ['onPointerDown', 'onKeyDown', 'onKeyUp']) {
      stopped = false;
      button.props[eventName]({stopPropagation:() => {stopped=true;}});
      assert.ok(stopped, eventName + ' does not trigger canvas dragging/Collapse keyboard handlers');
    }
    let removed = false, selected = false, restored = false, commandResult = true;
    const field = {value:'', readOnly:false, style:{cssText:''}, focus:() => {}, select:() => {selected=true;}, remove:() => {removed=true;}};
    Object.defineProperty(globalThis, 'document', {configurable:true, value:{
      activeElement:{focus:() => {restored=true;}}, createElement:() => field,
      body:{appendChild:() => {}}, execCommand:(command: string) => {assert.equal(command, 'copy'); return commandResult;},
    }});
    setNavigator({});
    await copyPathToClipboard(`${mount}/${file}`);
    assert.equal(field.value, `${mount}/${file}`);
    assert.ok(removed && selected && restored, 'HTTP fallback copies and restores focus without a leftover textarea');
    setNavigator({clipboard:{writeText:async () => {throw new Error('Denied');}}});
    await copyPathToClipboard(`${mount}/${root}`);
    assert.equal(field.value, `${mount}/${root}`, 'Clipboard permission failures use the fallback');
    commandResult = false;
    await assert.rejects(copyPathToClipboard(file), /Clipboard access/);
    await button.props.onClick({preventDefault:() => {}, stopPropagation:() => {}});
    assert.match(messages.pop() || '', /Unable to copy path/, 'Never report success when copying failed');
  } finally {
    for (const [key, descriptor] of [['navigator',navigatorDescriptor], ['document',documentDescriptor]] as const) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete (globalThis as any)[key];
    }
    message.success = success;
    message.error = error;
  }
  console.log('Workspace path copy: path mapping, file/folder/root/input controls, event isolation, clipboard fallback and error handling passed');
})();
