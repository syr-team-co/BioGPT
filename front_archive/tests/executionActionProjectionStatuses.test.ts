import assert from 'node:assert/strict';
import { deriveExecutionActionProjectionStatuses } from '../src/pages/BioLab/BioLabRuntimeUtils';

const completedWithStaleAxes = deriveExecutionActionProjectionStatuses({
  action_status: 'completed',
  status: 'success',
  execution_status: 'pending',
  result_status: 'not_reviewed',
  result_digest: {
    direct_answer: 'B 细胞是两组差异最大的细胞类型。',
    goal_status: 'met',
  },
});

assert.deepEqual(completedWithStaleAxes, {
  lifecycleStatus: 'completed',
  executionStatus: 'succeeded',
  resultStatus: 'conclusive',
});

const legacyWorkflowSuccess = deriveExecutionActionProjectionStatuses({
  status: 'done',
  execution_status: 'pending',
  result_status: 'not_reviewed',
  task_scientific_result: {
    answer: '输入数据完整，可以进入 QC。',
    completion_state: 'complete',
  },
});

assert.deepEqual(legacyWorkflowSuccess, {
  lifecycleStatus: 'completed',
  executionStatus: 'succeeded',
  resultStatus: 'conclusive',
});

const activeAction = deriveExecutionActionProjectionStatuses({
  action_status: 'running',
  status: 'running',
  execution_status: 'running',
  result_status: 'not_reviewed',
});

assert.deepEqual(activeAction, {
  lifecycleStatus: 'running',
  executionStatus: 'running',
  resultStatus: 'not_reviewed',
});
