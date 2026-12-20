// Compile task-display/receipt tests in memory; no app/server or user data.
import { build } from 'esbuild';
import { createRequire } from 'node:module';
for (const name of ['receiptCursor', 'taskResults', 'workspaceView', 'taskLineage', 'taskInputPaths', 'taskDependencyFocus', 'taskGraphInteraction', 'taskGraphScale', 'executionSessionPolling', 'mapCoreStart', 'taskCardPresentation', 'fileChangeVisibility', 'projectMap', 'taskUpdateView', 'taskLifecycle', 'taskPlanningChat', 'taskProposalRefresh', 'workerChatLoading', 'executionActionReconciliation', 'liveStateMerge', 'taskRevisionView', 'taskContinuation']) {
  const result = await build({ entryPoints: [`tests/${name}.test.ts`], bundle: true,
    platform: 'node', format: 'esm', write: false });
  await import(`data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`);
}

// Keep require.resolve source assertions relative to tests/, while bundling the
// imported TSX component normally. Node must resolve source paths, not run TSX.
const proposalButton = await build({ entryPoints: ['tests/taskProposalReviewButton.test.tsx'],
  bundle: true, packages: 'external', platform: 'node', format: 'cjs', write: false,
  plugins: [{ name: 'source-assertion-paths', setup(build) {
    build.onResolve({ filter: /.*/ }, args => args.kind === 'require-resolve'
      ? { path: args.path, external: true } : undefined);
  } }],
});
const proposalModule = { exports: {} };
new Function('require', 'module', 'exports', proposalButton.outputFiles[0].text)(
  createRequire(import.meta.url), proposalModule, proposalModule.exports);

const ui = await build({ stdin: { resolveDir: process.cwd(), loader: 'tsx', contents: `
  import React from 'react';
  import assert from 'node:assert/strict';
  import { renderToStaticMarkup } from 'react-dom/server';
  import { ReactFlowProvider } from 'reactflow';
  import TaskRunToolbar from './src/pages/BioLab/components/TaskRunToolbar';
  import ExecutionActionCard from './src/pages/BioLab/components/ExecutionActionCard';
  import ConsoleTerminal from './src/pages/BioLab/components/ConsoleTerminal';
  import TaskChangeSummary from './src/pages/BioLab/components/TaskChangeSummary';
  import TaskPublicationSummary from './src/pages/BioLab/components/TaskPublicationSummary';
  import TaskPhaseContent, { TaskPlanPreview } from './src/pages/BioLab/components/TaskPhaseContent';
  import TaskResultHistory from './src/pages/BioLab/components/TaskResultHistory';
  import TaskRunReferences from './src/pages/BioLab/components/TaskRunReferences';
  import TaskRunningIndicator from './src/pages/BioLab/components/TaskRunningIndicator';
  import CompactPathList from './src/pages/BioLab/components/CompactPathList';
  import TaskDependencyEdge from './src/pages/BioLab/components/TaskDependencyEdge';
  import ProjectMapGoals from './src/pages/SpecialistStudio/ProjectMapGoals';
  for (const [direction, color] of [['input','#2563eb'], ['output','#0d9488']]) {
    const edge = renderToStaticMarkup(<ReactFlowProvider><svg><TaskDependencyEdge id="a-b" source="a" target="b"
      sourceX={400} sourceY={30} targetX={10} targetY={200} sourcePosition="right" targetPosition="left"
      data={{direction,focusedTaskId:direction === 'input' ? 'b' : 'a'}} markerEnd="url(#arrow)" /></svg></ReactFlowProvider>);
    assert.ok(edge.includes('data-motion="opacity-wave"'), 'Selected adjacent links use opacity-wave navigation');
    assert.ok(edge.includes('data-animation-driver="frames"'), 'Paint opacity directly instead of relying on SVG animation support');
    assert.ok(!edge.includes('<animate'), 'No SMIL animation dependency for navigation');
    assert.ok(!edge.includes('<animateMotion'), 'Arrow positions never move along the route');
    assert.ok(edge.includes('opacity="0.9"') && edge.includes('stroke-width="0.7"'), 'Translucent arrows with a clearly visible highlight');
    assert.ok(!edge.includes('stroke="white"'), 'No opaque white outline');
    assert.match(edge, /pointer-events="none"/, 'Animated arrows do not intercept card/edge clicks');
    assert.ok(edge.includes(color));
    assert.ok(edge.includes('M400 30'), 'Route always starts at producer, even for a reverse-positioned edge');
    assert.ok(!edge.includes('marker-end='), 'Do not append a large arrowhead to the tiny chain');
  }
  const defaultEdge = renderToStaticMarkup(<ReactFlowProvider><svg><TaskDependencyEdge id="default"
    source="a" target="b" sourceX={0} sourceY={0} targetX={200} targetY={0}
    sourcePosition="right" targetPosition="left" /></svg></ReactFlowProvider>);
  assert.ok(!defaultEdge.includes('task-dependency-motion'), 'Missing selection draws only an ordinary line');
  const unrelatedEdge = renderToStaticMarkup(<ReactFlowProvider><svg><TaskDependencyEdge id="x-y"
    source="x" target="y" sourceX={0} sourceY={0} targetX={200} targetY={0}
    sourcePosition="right" targetPosition="left" data={{direction:'input',focusedTaskId:'b'}} />
    </svg></ReactFlowProvider>);
  assert.ok(!unrelatedEdge.includes('task-dependency-motion'), 'Stale animation data cannot decorate an unrelated link');
  const runningIndicator = (props = {}) => renderToStaticMarkup(<TaskRunningIndicator
    action={{status:'running'}} {...props} />);
  const runningOverlay = runningIndicator();
  assert.match(runningOverlay, /task-card-running-ring/);
  assert.match(runningOverlay, /<animateTransform[^>]*attributeName="transform"[^>]*type="rotate"/,
    'Rotation is owned by SVG, independently of canvas transforms and global CSS');
  assert.match(runningOverlay, /from="0 32 32" to="360 32 32" dur="1s" repeatCount="indefinite"/);
  assert.ok(runningOverlay.includes('</svg><span class="task-card-running-label"'),
    'Keep the stationary status label below the animated ring');
  assert.match(runningOverlay, /role="status" aria-label="Running"/);
  assert.match(runningOverlay, /pointer-events:none/, 'Pause and card inspection remain clickable through the overlay');
  assert.match(runningIndicator({compact:true}), /is-compact/);
  assert.match(runningIndicator({action:{status:'reviewing'}}), /aria-label="Running"/);
  assert.match(runningIndicator({action:{status:'running',pause_requested:true}}), /Pausing/);
  for (const status of ['awaiting_confirmation', 'confirmed', 'queued', 'paused', 'interrupted', 'completed', 'failed', 'cancelled']) {
    assert.equal(runningIndicator({action:{status}}), '', 'Only actively working tasks show a spinner');
  }
  assert.equal(runningIndicator({action:{status:'running',pause_state:'paused'}}), '', 'Pause acknowledgement stops the indicator');
  const goals = renderToStaticMarkup(<ProjectMapGoals onChange={() => {}} onReview={() => {}}
    milestones={[{milestone_id:'g1', title:'Keep working', status:'pending', focused:true},
      {milestone_id:'g2', title:'Previous delivery', status:'completed', focused:false},
      {milestone_id:'g3', title:'Review evidence', status:'awaiting_user_acceptance', focused:false,
       completion_claim:{evidence:['outputs/report.md']}}]} />);
  assert.ok(goals.includes('Unfinished (2)'));
  assert.match(goals, /Current focus/);
  assert.ok(goals.includes('Completed (1)'));
  assert.match(goals, /Accept completion/);
  assert.ok(goals.includes('outputs/report.md'));
  assert.doesNotMatch(goals, /<details[^>]*open|Current phase|Current task|Next step/);
  const change = renderToStaticMarkup(<TaskChangeSummary assessment={{change_summary:'Only colors change', execution_strategy:'reuse'}}
    diff={{fields:[{field:'inputs', before:['original.rds'], after:['annotated.rds'], added:['annotated.rds'], removed:['original.rds']}]}} />);
  assert.match(change, /Change summary/);
  assert.match(change, /Revise existing results/);
  assert.match(change, /<details><summary/);
  assert.doesNotMatch(change, /<details[^>]*open|Change scale:|Reuse:|Recompute:|Add:|Replace:|Delete:/);
  assert.match(change, /not evidence of execution/);
  assert.match(change, /Previous plan/);
  const scoped = renderToStaticMarkup(<TaskChangeSummary assessment={{scope_kind:'current_work', operations:['append'], change_summary:'Add threshold comparison'}}
    diff={{kind:'current_work_scope', operations:['append'], fields:[]}} />);
  assert.doesNotMatch(scoped, /Operation:/);
  assert.match(scoped, /this round only/);
  assert.doesNotMatch(scoped, /Added|removed|View plan changes|Previous plan|Execution strategy/);
  const publication = renderToStaticMarkup(<TaskPublicationSummary root="outputs/T022" publication={{
    directory:'sensitivity', replace:['plots/old.pdf'], remove:['obsolete.csv']}} />);
  assert.ok(publication.includes('outputs/T022/sensitivity'));
  assert.match(publication, /Replace with backup/);
  assert.match(publication, /Remove with backup/);
  assert.ok(publication.includes('plots/old.pdf'));
  assert.doesNotMatch(publication, /<details/);
  assert.ok(!publication.includes('runs/'));
  const render = (extra = {}) => renderToStaticMarkup(<TaskRunToolbar apiBaseUrl="" projectPath="/test"
    executionSessionId="s1" onSelect={() => {}} action={{action_id:'a1', version:5, plan_version:3,
      delivery_version:1, status:'running', execution_mode:'tool_loop', task_root_dir:'outputs/T001',
      execution_run_id:'r1', title:'Test', inputs:[], expected_outputs:[], output_files:[],
      completion_criteria:[], instruction:'test', risk_level:'standard', ...extra}} />);
  const running = render();
  assert.match(running, /Pause/);
  assert.doesNotMatch(running, /Task actions|Stop task|Plan v3|Execution attempt/);
  for (const status of ['running', 'paused', 'reviewing', 'queued_resources']) {
    assert.doesNotMatch(render({authority:'mapcore', status}), /Stop run|Task actions|Update|>Edit</);
    assert.match(render({authority:'mapcore', status}), /Cancel run/);
  }
  assert.match(render({authority:'mapcore', status:'paused'}), /Continue/);
  assert.match(render({authority:'mapcore', status:'interrupted'}), /Resume/);
  assert.match(render({authority:'mapcore', status:'interrupted'}), /Cancel run/);
  assert.match(render({authority:'mapcore', status:'stopping',cancel_requested:true}), /Cancelling/);
  assert.doesNotMatch(render({authority:'mapcore', status:'awaiting_confirmation'}), /Cancel run|Cancelling/);
  assert.doesNotMatch(render({authority:'mapcore', status:'completed'}), /Cancel run|Cancelling/);
  assert.doesNotMatch(render({authority:'mapcore', status:'stopping'}), /Pause|Continue|Resume|Stop run|Task actions/);
  assert.doesNotMatch(render({authority:'mapcore', status:'interrupted', result_status:'discarded'}), />Resume</);
  const pausing = render({pause_state:'pausing', pause_requested:true});
  assert.match(pausing, /Pausing/);
  assert.ok(!pausing.includes('waiting for the current tool'), 'Keep control button labels compact');
  assert.doesNotMatch(pausing, /Task actions/);
  const paused = render({pause_state:'paused', pause_requested:true});
  assert.match(paused, /Continue/);
  assert.doesNotMatch(paused, /Task actions/);
  assert.match(render({status:'interrupted'}), /Resume/);
  assert.doesNotMatch(render({status:'failed'}), /Resume|Rerun/);
  assert.match(render({status:'failed'}), /Update/);
  assert.match(render({status:'completed'}), /Update/);
  assert.match(render({status:'queued_resources'}), /Withdraw start/);
  assert.doesNotMatch(render({status:'queued_resources'}), /Task actions/);
  for (const status of ['awaiting_confirmation', 'running', 'paused', 'failed', 'completed']) {
    const withHistory = render({status, delivery_version:2, run_history:[{execution_run_id:'older-run',status:'completed',delivery_version:1}]});
    if (['failed','completed'].includes(status)) assert.match(withHistory, /Switch version/);
    else assert.doesNotMatch(withHistory, /Switch version/);
    assert.doesNotMatch(withHistory, /Previous results/, 'History is the only entry to previous results');
  }
  const card = (extra = {}) => renderToStaticMarkup(<ExecutionActionCard currentFolder="/test" executionSessionId="s1"
    onConfirm={async () => {}} action={{ action_id:'a1', task_no:'T023', version:4, delivery_version:3, authority:'mapcore',
      title:'Revise manuscript', instruction:'Update from actual results', status:'awaiting_confirmation',
      execution_mode:'tool_loop', task_root_dir:'outputs/T023', output_dir:'outputs/T023/revisions/v3',
      change_summary:'Only colors change', inputs:['outputs/T008/report.md'], expected_outputs:['report.md'], output_files:[],
      completion_criteria:['Verify outputs'], risk_level:'standard', code_provenance:{mode:'self_written',references:[]},
      specialist_plan:[{title:'Inspect source'},{title:'Update plots'},{title:'Write report'},{title:'Check result'}], ...extra }} />);
  const before = card();
  assert.doesNotMatch(before, /Review changes|Apply revised plan|Save for review/);
  assert.doesNotMatch(before, /Only colors change/, 'The change note stays in folded plan details');
  assert.equal((before.match(/v3/g) || []).length, 1, 'Delivery version is shown once');
  assert.match(before, /Awaiting confirmation/);
  assert.match(before, /Show all 4 steps/);
  assert.match(before, /Task plan/);
  assert.ok(before.includes('<strong>Input</strong>'), 'Pre-Run shows the saved Plan inputs');
  assert.ok(before.includes('outputs/T008'));
  assert.equal(before.split('<strong>Input</strong>').length - 1, 1);
  assert.match(card({inputs:[]}), /No inputs specified/);
  assert.match(card({inputs:undefined}), /No inputs specified/, 'Legacy plans without inputs still show the field');
  assert.doesNotMatch(before, /Operation|Not recorded/, 'Operation is retired for new and legacy plans');
  assert.match(before, />Edit</);
  assert.ok(before.includes('<strong>Skills</strong>'));
  assert.ok(before.includes('<strong>Reference</strong>'));
  assert.equal((before.match(/None specified/g) || []).length, 1);
  assert.match(before, /No user references added/);
  assert.match(before, /Upload file/);
  assert.match(before, /Add pasted text/);
  assert.doesNotMatch(before, /Check result/, 'Collapsed steps must not leave hidden list markers in the DOM');
  assert.doesNotMatch(before, /Plan details|Change note|Completion criteria|Reference code|Expected outputs|>Inputs</);
  const reviewPlan = renderToStaticMarkup(<TaskPlanPreview action={{action_id:'a1', title:'Threshold sensitivity',
    specialist_name:'inferCNV', status:'awaiting_confirmation', operations:['append'],
    specialist_plan:['Inspect scores','Compare thresholds','Summarize results',' ',{title:''}],
    planned_skills:[], code_provenance:{mode:'self_written',references:[]},
    task_root_dir:'outputs/T022', version:1, inputs:[], expected_outputs:[], completion_criteria:[], output_files:[], instruction:'Plan', risk_level:'standard'}} />);
  for (const label of ['Task name','Task plan','Input','Expected Output','Skills','Reference']) {
    assert.ok(reviewPlan.includes('<strong>' + label + '</strong>'));
  }
  assert.match(reviewPlan, /Threshold sensitivity/);
  assert.doesNotMatch(reviewPlan, /<strong>Specialist<|inferCNV/, 'Reviewing a plan does not repeat the bound Specialist');
  assert.doesNotMatch(reviewPlan, /Operation/);
  assert.equal((reviewPlan.match(/<li>/g) || []).length, 3);
  assert.doesNotMatch(reviewPlan, /Results:|Only reviewed results|Show all|Completion criteria|Change summary/);
  assert.ok(!reviewPlan.includes('outputs/T022'));
  for (const compact of [true, false]) {
    const legacyPlan = renderToStaticMarkup(<TaskPhaseContent compact={compact} action={{action_id:'old',title:'Legacy plan',
      status:'awaiting_confirmation',specialist_plan:['Read input'],operations:[],change_summary:'Old update',
      version:1,inputs:[],expected_outputs:[],completion_criteria:[],output_files:[],instruction:'Read input',risk_level:'standard'}} />);
    assert.doesNotMatch(legacyPlan, /Operation/);
    assert.match(legacyPlan, /Task plan/);
    assert.ok(legacyPlan.includes('<strong>Input</strong>'));
    assert.match(legacyPlan, /No inputs specified/);
    assert.ok(legacyPlan.includes('<strong>Expected Output</strong>'));
    assert.match(legacyPlan, /No expected outputs recorded/);
  }
  for (const compact of [true, false]) {
    const plannedOutput = renderToStaticMarkup(<TaskPhaseContent compact={compact}
      projectPath="/app/files/demo" onOpenInput={() => {}} action={{action_id:'planned', status:'awaiting_confirmation',
        title:'Plan', inputs:[], specialist_plan:['Write report'], expected_outputs:['report.md','tables/summary.csv','report.md']}} />);
    assert.match(plannedOutput, /Expected Output/);
    assert.match(plannedOutput, /report.md/);
    assert.ok(plannedOutput.includes('tables'));
    assert.doesNotMatch(plannedOutput, /No expected outputs recorded/);
    assert.doesNotMatch(plannedOutput, /task-input-tree|Preview /, 'Future outputs are declared paths, not browsable existing files');
    if (compact) {
      assert.match(plannedOutput, /2 planned outputs/);
      assert.doesNotMatch(plannedOutput, /<details[^>]*open/, 'Planned output list starts folded');
    }
  }
  const compactInputs = renderToStaticMarkup(<TaskPhaseContent compact action={{action_id:'a',status:'awaiting_confirmation',
    title:'Plan',inputs:['outputs/T024/objects/epithelial.rds', 'outputs/T024/tables/markers.csv',
      'outputs/T024/objects/epithelial.rds'],specialist_plan:['Read inputs']}} />);
  assert.match(compactInputs, /2 sources/);
  assert.doesNotMatch(compactInputs, /<details[^>]*open/, 'Canvas inputs are folded by default');
  const previewInput = renderToStaticMarkup(<CompactPathList paths={['/workspace/project_data/report.md']}
    onOpenPath={() => {}} />);
  // Server rendering exposes the folded directory; browser QA covers expansion and preview.
  assert.ok(previewInput.includes('workspace/project_data'));
  const proseInput = renderToStaticMarkup(<CompactPathList paths={['T024 object and cluster/QC tables']}
    onOpenPath={() => {}} />);
  assert.ok(proseInput.includes('T024 object and cluster/QC tables'));
  assert.doesNotMatch(proseInput, /Preview |ant-collapse/, 'Descriptions are not fake file links');
  for (const status of ['awaiting_confirmation', 'completed']) {
    const inputCard = renderToStaticMarkup(<ExecutionActionCard currentFolder="/app/files/demo"
      onOpenArtifactPreview={() => {}} action={{action_id:'input-test',status,title:'Input test',version:1,
        inputs:['outputs/T024/objects/result.rds','outputs/T024/tables'],specialist_plan:['Read inputs'],
        expected_outputs:[],completion_criteria:[],output_files:[],planned_skills:[],instruction:'Read inputs',risk_level:'standard'}} />);
    assert.match(inputCard, /data-testid="task-input-tree"/, 'Pre-Run and Post-Run share the browsable Input tree');
    assert.ok(inputCard.includes('aria-label="Open input outputs/T024"'));
  }
  const oldDescription = renderToStaticMarkup(<CompactPathList projectPath="/app/files/demo"
    paths={['T024 object and cluster/QC tables']} onOpenPath={() => {}} />);
  assert.match(oldDescription, /No browsable project path recorded/);
  assert.doesNotMatch(oldDescription, /aria-label="Open input|Preview /);
  const withResources = card({planned_skills:[{skill_id:'guide', display_name:'Analysis guide'}],
    code_provenance:{mode:'referenced',references:[{title:'Specialist-selected script',locator:'scripts/reference.R'}]},
    user_references:[{reference_id:'att_user',attachment_id:'att_user',source:'upload',name:'user-manual.pdf',path:'media/documents/user-manual.pdf',
      mounted_path:'/workspace/project_data/media/documents/user-manual.pdf'}]});
  assert.match(withResources, /Analysis guide/);
  assert.match(withResources, /user-manual.pdf/);
  assert.ok(!withResources.includes('Specialist-selected script') && !withResources.includes('scripts/reference.R'),
    'Reference shows only files explicitly attached by the user');
  assert.doesNotMatch(before, /missing a verification hash|No Skill selected|Previous successful results retained|Ready to start/);
  assert.match(before, /<button(?![^>]*disabled)[^>]*><span>Run</);
  const afterDiscard = card({status:'awaiting_confirmation', result_status:'not_reviewed',
    execution_run_id:null, summary:'', run_history:[{execution_run_id:'discarded-run',status:'interrupted',delivery_version:3}]});
  assert.match(afterDiscard, /data-task-phase="before"/);
  assert.match(afterDiscard, /<button(?![^>]*disabled)[^>]*><span>Run</);
  assert.match(afterDiscard, /Task plan|History/);
  assert.doesNotMatch(afterDiscard, /Outputs discarded|>Rerun<|>Resume<|>Summary</);
  const activeCard = card({status:'running', execution_status:'succeeded', summary:'Stale previous result', tool_calls:[
    {call_id:'c7',sequence:7,tool:'read_file',args:{},status:'running',decision_summary:'Inspect current input'}]});
  assert.match(activeCard, /data-task-phase="during"/);
  assert.match(activeCard, /Current status/);
  assert.equal((activeCard.match(/>Running</g) || []).length, 1, 'Running status is not duplicated in the header');
  assert.equal((activeCard.match(/>Task plan</g) || []).length, 1, 'Running plan has one heading, not nested duplicate panels');
  assert.match(activeCard, /Inspect source/);
  assert.match(activeCard, /Show all 4 steps/);
  assert.ok(activeCard.includes('<strong>Skills</strong>'));
  assert.ok(activeCard.includes('<strong>Reference</strong>'));
  assert.doesNotMatch(activeCard, /#7 read_file|Inspect current input|Current activity|Recently completed|Latest call|View Tool Calls|Check result/);
  assert.doesNotMatch(activeCard, /Stale previous result|>Run<|>Summary</);
  assert.match(card({status:'reviewing',execution_status:'succeeded'}), /Running/);
  assert.doesNotMatch(card({status:'reviewing',execution_status:'succeeded'}), />Completed</);
  assert.match(card({status:'completed',result_digest:{direct_answer:'Six verified figures'}}), /Six verified figures/);
  for (const authority of ['mapcore', undefined]) {
    const emptyResult = card({status:'completed', authority});
    for (const label of ['Status', 'Summary', 'Input', 'Output', 'FileChanges', 'Skills', 'Ref']) {
      assert.ok(emptyResult.includes('<strong>' + label + '</strong>'), label + ' is always visible after execution');
    }
    assert.match(emptyResult, /Succeeded/);
    assert.doesNotMatch(emptyResult, /<strong>Version</);
    assert.equal((emptyResult.match(/>T023 · v3</g) || []).length, 1, 'Version is a single header label, not an additional field');
    assert.ok(emptyResult.includes('<strong>FileChanges</strong>'));
    assert.ok(emptyResult.includes('<strong>Ref</strong>'));
    assert.match(emptyResult, /No file changes recorded for this run/);
    assert.match(emptyResult, /No references recorded for this run/);
    assert.match(emptyResult, /No planned Skill usage recorded for this run/);
  }
  const loadingResult = renderToStaticMarkup(<TaskResultHistory apiBaseUrl="" projectPath="/test" actionId="a1" runId="r1" />);
  assert.match(loadingResult, /FileChanges/);
  assert.ok(loadingResult.includes('<strong>Ref</strong>'));
  assert.ok(loadingResult.includes('<strong>Skills</strong>'));
  assert.match(loadingResult, /Loading/);
  assert.doesNotMatch(loadingResult, /No file changes recorded|No references recorded/);
  const pastedReference = renderToStaticMarkup(<TaskRunReferences emptyText="Empty" references={[
    {reference_id:'text1',title:'Pasted reference',source_type:'pasted_text',provided:true,usage_status:'provided',
      text:'<script>not executable</script> code ends here'},
    {reference_id:'text2',title:'Chat reference',origin:'chat',provided:true,usage_status:'provided',text:'Second original'},
  ]} />);
  assert.match(pastedReference, /Provided for this run/);
  assert.match(pastedReference, /Pasted text/);
  assert.match(pastedReference, /From chat/);
  assert.match(pastedReference, /View reference text/);
  assert.match(pastedReference, /&lt;script&gt;not executable/);
  assert.match(pastedReference, /code ends here/);
  assert.match(pastedReference, /Second original/);
  assert.doesNotMatch(pastedReference, /<script>|Read in Tool Call|>Read<|undefined|Used/);
  const readReference = renderToStaticMarkup(<TaskRunReferences emptyText="Empty" references={[
    {reference_id:'file1',title:'Guide',path:'docs/guide.R',source_type:'upload',provided:true,usage_status:'read',call_id:'c1'},
    {title:'Historical guide',path:'docs/legacy.R',call_id:'c2'},
  ]} />);
  assert.match(readReference, /Uploaded file/);
  assert.match(readReference, /Provided for this run/);
  assert.match(readReference, /Read in Tool Call c1/);
  assert.match(readReference, /Read in Tool Call c2/);
  assert.ok(readReference.includes('docs/guide.R'));
  assert.doesNotMatch(readReference, /View reference text|undefined/);
  assert.match(card({status:'failed',error:'Model connection failed'}), /Model connection failed/);
  const reviewConsole = renderToStaticMarkup(<ConsoleTerminal title="Robin" logs={[]}
    collapsed={false} onToggleCollapse={() => {}} toolCallsSelectionRequest={1}
    executionSession={{session_id:'s1', language:'tool', status:'reviewing', worker_id:1, worker_type:'analysis',
      current_action:{action_id:'a1', status:'reviewing', execution_mode:'tool_loop', execution_run_id:'r1', version:1,
        title:'Review plots', instruction:'Review plots', inputs:[], expected_outputs:[], output_files:[], completion_criteria:[], risk_level:'standard',
        tool_calls:[{call_id:'c1',sequence:1,tool:'read_file',args:{path:'report.md'},status:'completed',result:'Retained receipt'}]},
      steps_total:0, checkpoints_total:0, planned_steps_total:0, planned_steps:[]}} />);
  assert.match(reviewConsole, /data-testid="tool-calls-panel"/, 'A reviewing card opens Tool Calls directly');
  assert.doesNotMatch(reviewConsole, /role="tablist"|>Events</, 'No nested Events or Tool Calls tabs');
  assert.match(reviewConsole, /Tool Call 1/);
  assert.doesNotMatch(reviewConsole, /After approval, Specialist Tool Calls/, 'Review does not erase execution receipts');
  assert.match(card({status:'failed',error:'Model connection failed',result_digest:{direct_answer:'Old result'}}), /Summary/);
  assert.doesNotMatch(card({status:'completed',planned_skills:[{skill_id:'unused'}],
    code_provenance:{mode:'referenced',references:[{title:'Unused reference'}]}}), /Unused reference|>Task plan</);
  assert.doesNotMatch(card({status:'failed',error:'Model connection failed',result_digest:{direct_answer:'Old result'}}), /Old result/);
  const phase = (extra, compact = false) => renderToStaticMarkup(<TaskPhaseContent compact={compact} action={{action_id:'a',status:'running',title:'Test',
    instruction:'Plan',inputs:[],expected_outputs:[],completion_criteria:[], output_files:[],version:1, risk_level:'standard',
    operations:['append'],execution_run_id:'r', activity:{run_id:'r',
      latest_call:{call_id:'c2',sequence:2,tool:'run_shell',status:'running',description:'Generate sensitivity plot'},
      last_completed_call:{call_id:'c1',sequence:1,tool:'read_file',status:'completed',description:'Read existing scores'}},...extra}}
    onShowToolCalls={() => {}} />);
  for (const compact of [true, false]) {
    for (const [status, label] of [['running','Running'],['paused','Paused'],['stopping','Stopping'],['queued_resources','Queued'],['reviewing','Running']]) {
      const content = phase({status}, compact);
      assert.match(content, /Current status/);
      assert.doesNotMatch(content, /task-plan-inputs|task-plan-expected-outputs/, 'Running keeps its agreed compact structure');
      assert.ok(content.includes('>' + label + '<'));
      for (const heading of ['Task plan','Skills','Reference']) assert.ok(content.includes('<strong>' + heading + '</strong>'));
      assert.doesNotMatch(content, /Current activity|Recently completed|Latest call|Generate sensitivity plot|Read existing scores|run_shell|read_file|View Tool Calls/);
    }
  }
  assert.doesNotMatch(phase({}), /%|Expected outputs|Completion criteria/);
  assert.equal(phase({}), phase({activity:undefined}), 'Tool progress is confined to the Tool Calls panel');
  assert.match(card({status:'interrupted'}), /Interrupted/);
  const pending = { action_id:'a1', version:1, execution_run_id:'r1', status:'awaiting_confirmation',
    execution_mode:'tool_loop', title:'Test', instruction:'test', tool_calls:[] };
  const session = (current_action) => ({session_id:'s1', status:'idle', language:'tool', current_action});
  const terminal = (summaryAction, detailsAction, cells = []) => renderToStaticMarkup(<ConsoleTerminal
    title="Test" logs={[]} cells={cells} collapsed={false} onToggleCollapse={() => {}}
    executionSession={session(summaryAction)} executionSessionDetails={session(detailsAction)} />);
  const failed = {...pending, status:'failed', updated_at:'2026-09-20T03:00:00Z'};
  assert.match(terminal(pending, failed), /Tool loop: failed/);
  assert.doesNotMatch(terminal(pending, failed), /Tool loop: awaiting_confirmation|Tool loop: idle/);
  const old = {...failed, tool_calls:[{call_id:'old1',sequence:1,tool:'old_tool',args:{},result:'old_result',status:'completed'}]};
  const rerun = {...pending, status:'running', execution_run_id:'r2', attempt_no:2};
  assert.match(terminal(old, rerun), /Tool loop: running/);
  assert.match(terminal(old, rerun), /Waiting for the first Tool Call/);
  const pausedBeforeTools = {...rerun, pause_state:'paused'};
  assert.match(terminal(pausedBeforeTools, pausedBeforeTools), /Paused before the first Tool Call/);
  const summaryOnly = {...rerun, status:'completed', tool_call_count:13, tool_calls:[]};
  assert.match(terminal(summaryOnly, summaryOnly), /13 calls/);
  assert.match(terminal(summaryOnly, summaryOnly), /recorded but their details have not loaded/);
  assert.doesNotMatch(terminal(summaryOnly, summaryOnly), /After approval/);
  assert.match(terminal(failed, failed), /No Tool Calls recorded for this run/);
  assert.doesNotMatch(terminal(old, rerun, [{turnNumber:1,stdout:'old_cell_result',status:'success'}]), /old_tool|old_result|old_cell_result/);
  assert.match(terminal(old, old), /old_tool/, 'Calls render immediately without a tab-selection request');
  assert.match(terminal(old, old), /aria-label="Expand Tool Calls"/);
  const diagnosticConsole = renderToStaticMarkup(<ConsoleTerminal title="Robin" logs={[
    {type:'log',timestamp:'09:00:00',content:'Connecting to model'},
    {type:'error',timestamp:'09:00:10',content:'Model connection failed'},
  ]} collapsed={false} onToggleCollapse={() => {}} executionSession={session(failed)} />);
  assert.match(diagnosticConsole, /data-testid="tool-calls-diagnostic" role="alert"/);
  assert.match(diagnosticConsole, /Model connection failed/);
  assert.doesNotMatch(diagnosticConsole, /Connecting to model|>Events</,
    'Only the latest compact diagnostic is shown; no full event stream');
  const legacyConsole = renderToStaticMarkup(<ConsoleTerminal title="Legacy" logs={[]}
    collapsed={false} onToggleCollapse={() => {}} cells={[{filename:'old.py',turnNumber:1,
      code:'print(1)',stdout:'legacy receipt',status:'success'}]} />);
  assert.match(legacyConsole, /legacy_notebook_cell|Tool Call 1/);
  assert.match(legacyConsole, /legacy receipt/);
  console.log('Task card control rendering tests passed');
` }, bundle: true, packages: 'external', platform: 'node', format: 'cjs', write: false });
const compiled = { exports: {} };
new Function('require', 'module', 'exports', ui.outputFiles[0].text)(createRequire(import.meta.url), compiled, compiled.exports);
