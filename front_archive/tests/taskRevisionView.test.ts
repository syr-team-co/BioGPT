import assert from 'node:assert/strict';
import { taskChangeView, planDiffFieldLabel } from '../src/pages/BioLab/TaskRevisionUtils';

assert.deepEqual(taskChangeView({change_summary:'Only colors change', execution_strategy:'reuse'}),
  {summary:'Only colors change', strategy:'Revise existing results'});
assert.equal(taskChangeView({change_summary:'Start again', execution_strategy:'rebuild'}).strategy, 'Rebuild from scratch');
assert.deepEqual(taskChangeView({scale:'minor', reason:'Old saved draft', reuse:['Existing plots']}),
  {summary:'Old saved draft', strategy:'Revise existing results'});
assert.equal(taskChangeView({scale:'full', reason:'Old rebuild'}).strategy, 'Rebuild from scratch');
assert.equal(planDiffFieldLabel('inputs'), 'Inputs');
console.log('Compact task revision and legacy compatibility tests passed');
