// Real graph and viewers; only synthetic task data, no project/credential/model access.
import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Button } from 'antd';
import PlanGraph, { type PlanGraphNodeLike } from '../../src/pages/BioLab/components/PlanGraph';
import ArtifactPreviewDrawer from '../../src/pages/BioLab/components/ArtifactPreviewDrawer';
import '../../src/pages/BioLab/index.scss';

const noop = () => {};
const figure = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="1800" viewBox="0 0 1200 1800"><rect width="1200" height="1800" fill="white"/><text x="100" y="100" font-size="40">Synthetic figure · preview regression</text><path d="M100 1500L100 250M100 1500L1100 1500" fill="none" stroke="#64748b" stroke-width="4"/><path d="M150 1400L400 1000L650 1100L900 450L1050 300" fill="none" stroke="#7c3aed" stroke-width="10"/></svg>');
const baseNodes: PlanGraphNodeLike[] = ['T037', 'T038'].map((id, index) => ({
  id, task_no:id, label:`${id} · Figure preview test`, task_title:`${id} · Figure preview test`,
  status:'completed', type:'execution_action', action_id:id, action_version:3,
  action_status:'completed', execution_run_id:`mock-run-${id}`, execution_session_id:'mock-session',
  selected_worker_name:'Robin', outputs:['outputs/mock/figure.png'],
  dependencies:index ? ['T037'] : [], summary:'Synthetic results for preview persistence testing.',
}));

function Fixture() {
  const [tick, setTick] = useState(0);
  const [visible, setVisible] = useState(false);
  const [selected, setSelected] = useState<string>();
  const [project, setProject] = useState('/mock/project-a');
  useEffect(() => {
    const interval = window.setInterval(() => setTick(previous => previous + 1), 1200);
    return () => window.clearInterval(interval);
  }, []);
  // New node objects emulate normal Workspace polling, never a new task identity.
  const plan = {nodes:baseNodes.map(node => ({...node, updated_at:String(tick)}))};
  return <div style={{height:'100dvh', display:'flex', flexDirection:'column', fontFamily:'Arial,sans-serif'}}>
    <header style={{padding:12, display:'flex', gap:16, alignItems:'center'}}>
      <strong>Persistent task details · isolated test</strong>
      <span data-testid="poll-counter">Live refresh: {tick}</span>
      <Button onClick={() => setProject(value => value.endsWith('a') ? '/mock/project-b' : '/mock/project-a')}>Switch mock project</Button>
      <span>No real files, login or model calls.</span>
    </header>
    <div style={{flex:1, minHeight:0}}>
      <PlanGraph plan={plan} projectPath={project} nodeStatuses={{}} onRunNode={noop} onApproveNode={noop}
        getNodeWorkerName={() => 'Robin'} getNodeWorkerOptions={() => []} onBindNodeWorker={noop}
        nodeBindingLoadingMap={{}} onClearPlan={noop} onNodeClick={node => setSelected(node.id)} activeNodeId={selected}
        onNodePause={noop} onNodeCancel={noop} onNodeDelete={noop} onPauseRun={noop} onResumeRun={noop}
        onCancelRun={noop} runControlLoading={false} executionMode="manual" onExecutionModeChange={noop}
        runState="completed" collapsed={false} onToggleCollapse={noop} canvasMode
        renderPlanDetails={node => <div data-testid="fixture-details-scroll" style={{maxHeight:'65dvh', overflow:'auto'}}>
          <h3>{node.task_no} · v3 · Robin</h3>
          <p>Summary: synthetic published results.</p>
          <details open><summary>Output files</summary>
            <details data-testid="fixture-output-folder"><summary>figures/</summary>
              <Button onClick={() => setVisible(true)}>module_location_variation.png</Button>
            </details>
          </details>
          {Array.from({length:16}, (_, index) => <p key={index}>Preserved detail row {index + 1}</p>)}
          <Button onClick={() => setVisible(true)}>Preview figure at bottom</Button>
        </div>} />
    </div>
    <ArtifactPreviewDrawer visible={visible} artifact={{id:1,run_id:1,node_id:'T037',path:'outputs/mock/module_location_variation.png'}}
      resolvedPath="/mock/project-a/outputs/mock/module_location_variation.png"
      previewData={{type:'image',imgResult:figure}} loading={false} onClose={() => setVisible(false)} onRefresh={noop} />
  </div>;
}

createRoot(document.getElementById('root')!).render(<Fixture />);
