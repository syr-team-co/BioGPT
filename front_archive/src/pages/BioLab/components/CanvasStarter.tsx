import React, { useEffect, useState } from 'react';
import { Button, Dropdown, message } from 'antd';
import type { WorkerScopeRef } from '../BioLabTypes';
import { CopyOutlined, PlusOutlined } from '@ant-design/icons';
import { copyText } from '../../../utils/copyText';

const example = 'Check which data files are available in this project. Propose a task plan for a data quality report and wait for my approval.';

export default function CanvasStarter({ showTeam, chooseSpecialist, team, draft }: {
  showTeam: () => void; chooseSpecialist: () => void;
  team: WorkerScopeRef[]; draft: (worker: WorkerScopeRef, prompt: string) => void;
}) {
  // A project can briefly have no visible cards while its saved plan loads.
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setReady(true), 350);
    return () => window.clearTimeout(timer);
  }, []);
  if (!ready) return null;
  const copyExample = async () => {
    try {
      await copyText(example);
      message.success('Example copied. Paste it into Chat and edit before sending.');
    } catch {
      message.warning('Select the example text and copy it manually.');
    }
  };
  return <section className="canvas-starter" aria-label="Start a task">
    <div>
      <h2>Plan a task with a Specialist</h2>
      <p>{team.length ? 'Choose a Specialist in the message bar below.' : 'Add a Specialist to start a conversation.'}
        {' '}Ask for a plan, review it here and select <strong>Run</strong> when ready.</p>
      <blockquote>{example}</blockquote>
      <div className="canvas-starter-actions">
        {!team.length && <Button data-bio-help="canvas.add" type="primary" icon={<PlusOutlined />}
          onClick={() => { showTeam(); chooseSpecialist(); }}>Add Specialist</Button>}
        {team.length === 1 && <Button data-bio-help="canvas.draft" type="primary"
          onClick={() => draft(team[0], example)}>Try in Chat</Button>}
        {team.length > 1 && <Dropdown trigger={['click']} menu={{
          items: team.map((worker, i) => ({ key: String(i), label: worker.workerName || worker.workerType })),
          onClick: ({ key }) => draft(team[Number(key)], example),
        }}><Button data-bio-help="canvas.draft" type="primary">Try with…</Button></Dropdown>}
        <Button type="text" data-bio-help="canvas.example" icon={<CopyOutlined />} onClick={copyExample}>Copy example</Button>
      </div>
    </div>
  </section>;
}
