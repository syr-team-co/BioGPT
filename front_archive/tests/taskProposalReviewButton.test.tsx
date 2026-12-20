import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { TaskProposalReviewButton } from '../src/pages/BioLab/components/TaskRunToolbar';
import SpecialistChatComposer from '../src/pages/BioLab/components/SpecialistChatComposer';

for (const status of ['ready', 'stale', 'failed', 'running', 'queued', 'blocked']) {
  const html = renderToStaticMarkup(<TaskProposalReviewButton card status={status}
    runId="proposal_new_ggsci" onReview={() => undefined} />);
  assert.match(html, /<button/);
  assert.match(html, /Review changes/);
  assert.match(html, /data-planning-run-id="proposal_new_ggsci"/);
  assert.match(html, /<span>Review changes<\/span><\/button>/,
    'Keep the action label short; proposal status belongs outside the button');
  assert.doesNotMatch(html, /ant-btn-background-ghost/,
    'Global primary-button backgrounds must not make a ghost label blue on blue');
  assert.doesNotMatch(html, /Adopt revised plan/, 'The card entry reviews; it never applies or starts work');
}
const reviewed: string[] = [];
let stopped = false;
const element = TaskProposalReviewButton({ card: true, status: 'ready', runId: 'proposal_new_ggsci',
  onReview: id => reviewed.push(id!) })!;
const button = element.props.children[0];
assert.equal(element.props.style.width, '100%', 'Constrain the flex-start canvas child to the card content width');
assert.equal(element.props.style.minWidth, 0);
assert.equal(element.props.style.maxWidth, '100%');
assert.equal(button.props.style.whiteSpace, 'normal', 'Narrow cards wrap instead of overflowing');
assert.equal(button.props.style.maxWidth, '100%');
assert.equal(button.props.type, 'default', 'Review is a readable secondary action, not another primary button');
assert.equal(element.props.children[1].props.children, 'Awaiting approval');
const detailEntry = TaskProposalReviewButton({ status: 'ready', onReview: () => undefined })!;
assert.equal(detailEntry.props.children[0].props.type, 'link');
assert.equal(detailEntry.props.children[1].props.children, 'Awaiting approval');
const withError = TaskProposalReviewButton({ card: true, status: 'failed', error: 'long_unbroken_error', onReview: () => undefined })!;
assert.equal(withError.props.children[2].props.style.overflowWrap, 'anywhere', 'Error text stays inside the card too');
button.props.onClick({ stopPropagation: () => { stopped = true; } });
assert.deepEqual(reviewed, ['proposal_new_ggsci']);
assert.equal(stopped, true, 'Review does not also trigger the canvas card click/Chat');
assert.equal(TaskProposalReviewButton({ onReview: () => undefined }), null);
for (const status of ['applied', 'discarded', 'cancelled', 'aborted']) {
  assert.equal(TaskProposalReviewButton({ status, runId: 'proposal_old', onReview: () => undefined }), null,
    'Finished/discarded pointers must not expose an old review entry');
}

const graph = readFileSync(require.resolve('../src/pages/BioLab/components/PlanGraph.tsx'), 'utf8');
assert.match(graph, /onReview=\{id => requestCardCommand\('review-proposal', id\)\}/,
  'The original graph card routes to Review, not Modify Chat');
assert.match(graph, /detailsPinned && ctx.drawerHost.current && <Drawer/,
  'Review mounts in the pinned task drawer, not the transient hover preview');
assert.doesNotMatch(graph, /Review the plan, inputs, outputs, planned Skills/,
  'Full approval instructions belong in task details, not the narrow canvas card');
assert.doesNotMatch(graph, /· Previous version available|Original completed/,
  'A retained result must not displace the current update status or overflow a tag');
assert.match(graph, /updateView\.retained \? updateView\.label/);
assert.doesNotMatch(graph, /Previous result available/,
  'The current card does not repeat historical-result banners; results stay in History');
assert.match(graph, /taskCardState\(/, 'Canvas and detail use the same lifecycle labels');
assert.match(graph, /isAwaitingActionConfirmation && <Button[^\n]+requestCardCommand\('start'\)/,
  'The compact card must still open the existing start/approval flow');
const toolbar = readFileSync(require.resolve('../src/pages/BioLab/components/TaskRunToolbar.tsx'), 'utf8');
assert.match(toolbar, /command.type === 'review-proposal' && action.authority !== 'mapcore'\) void reviewPlanning\(command.planningRunId\)/);
assert.match(toolbar, /!historical && action.authority !== 'mapcore' && <TaskProposalReviewButton/,
  'MapCore saves directly to Plan, without a separate Review changes entry');
assert.match(graph, /node.authority !== 'mapcore' && <TaskProposalReviewButton/);
assert.match(toolbar, /receipt.status === 'plan_saved'/, 'Direct Save refreshes Plan rather than opening Review');
assert.doesNotMatch(toolbar, /Previous successful results retained|Versions and results|One version may have multiple executions/);
assert.doesNotMatch(toolbar, /Back to current task/);
assert.doesNotMatch(toolbar, /historical \? <>[\s\S]+Delete execution<\/Button>}<\/> : <Space/,
  'Historical browsing must use the same footer action group as the current version');
for (const source of [toolbar, graph]) {
  assert.match(source, /Reject results/);
  assert.match(source, /Reject plan/);
  assert.doesNotMatch(source, /Discard this version|Discard this run|Discard this plan|>Modify<\/Button>|>Stop run</);
}
assert.match(toolbar, /command.type === 'discard-plan' && pending/);
const chatDrawer = readFileSync(require.resolve('../src/pages/BioLab/components/WorkerChatDrawer.tsx'), 'utf8');
assert.doesNotMatch(chatDrawer, /Discuss changes here|planContext|onClearPlanContext/,
  'The composer must not render the task modification context banner');
assert.match(chatDrawer, /prefill=\{draftPrefill\}/, 'Modify still prefills the original Specialist Chat');
assert.doesNotMatch(chatDrawer, /minHeight: 180/,
  'Transcript flex minimum must not push the composer out of a short drawer');
assert.match(chatDrawer, /boxSizing: 'border-box'/,
  'Transcript padding must be included in its allocated height');
assert.match(chatDrawer, /data-testid="specialist-chat-footer" style=\{\{ flexShrink: 0/);

const composer = (props: Partial<React.ComponentProps<typeof SpecialistChatComposer>> = {}) =>
  renderToStaticMarkup(<SpecialistChatComposer sending={false} loadingHistory={false}
    uploading={false} attachmentCount={0} onSend={() => undefined} {...props}>
    <button aria-label="Attach file">Attach</button>
  </SpecialistChatComposer>);
const idle = composer();
assert.match(idle, /placeholder="Message Specialist…"/);
assert.doesNotMatch(idle, /Send to Specialist|assigned tasks, scripts/);
assert.match(idle, /<button[^>]*aria-label="Send message"[^>]*disabled/);
const withAttachment = composer({ attachmentCount: 1 });
assert.doesNotMatch(withAttachment, /<button[^>]*aria-label="Send message"[^>]*disabled/);
assert.match(composer({ attachmentCount: 1, uploading: true }), /<button[^>]*aria-label="Send message"[^>]*disabled/);
const sending = composer({ sending: true, onStop: () => undefined });
assert.match(sending, /aria-label="Stop reply"/);
assert.doesNotMatch(sending, /<button[^>]*aria-label="Stop reply"[^>]*disabled|<textarea[^>]*disabled/,
  'The compact composer must keep Stop available and allow drafting during a reply');
assert.doesNotMatch(composer({ loadingHistory: true }), /<textarea[^>]*disabled/);
const chatHook = readFileSync(require.resolve('../src/pages/BioLab/hooks/useWorkerChat.ts'), 'utf8');
const startVerification = readFileSync(require.resolve('../src/pages/BioLab/MapCoreActions.tsx'), 'utf8');
assert.doesNotMatch(startVerification, /Modal|TaskPublicationSummary/, 'Start must not open a second approval dialog');
assert.match(chatHook, /await verifyMapCoreStart\(apiBaseUrl, currentFolder, action\)/);
assert.match(chatHook, /approval_hash: verified\?\.approvalHash/, 'One-click Start still sends the verified approval receipt');
assert.match(chatHook, /\.\.\.\(verified\?\.selection \|\| \{\}\)/, 'The confirmed profile must match its receipt');
assert.match(chatHook, /task_plan_context: planningChat\?\.scopeKey === workerKey \? taskPlanningRequest\(planningChat\.context\) : undefined/,
  'Hiding the banner must preserve the scoped task/version binding in Chat requests');
console.log('Direct proposal review button and graph command wiring tests passed');
