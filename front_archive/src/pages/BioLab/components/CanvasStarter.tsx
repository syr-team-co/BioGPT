import React, { useEffect, useState } from 'react';
import { Button, message } from 'antd';
import { CopyOutlined, PlusOutlined, TeamOutlined } from '@ant-design/icons';
import { copyText } from '../../../utils/copyText';

const example = 'Check which data files are available in this project. Propose a task plan for a data quality report and wait for my approval.';

export default function CanvasStarter({ hasTeam, teamVisible, showTeam, chooseSpecialist }: {
  hasTeam: boolean; teamVisible: boolean; showTeam: () => void; chooseSpecialist: () => void;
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
      <p>{hasTeam ? 'Choose Chat on a Specialist in Team.' : 'Add a Specialist, then choose Chat on their card in Team.'}
        {' '}Ask for a plan, review it here and select <strong>Run</strong> when ready.</p>
      <blockquote>{example}</blockquote>
      <div className="canvas-starter-actions">
        {!hasTeam
          ? <Button data-bio-help="canvas.add" type="primary" icon={<PlusOutlined />}
              onClick={() => { showTeam(); chooseSpecialist(); }}>Add Specialist</Button>
          : !teamVisible && <Button data-bio-help="canvas.team" type="primary" icon={<TeamOutlined />}
              onClick={showTeam}>Show team</Button>}
        <Button data-bio-help="canvas.example" icon={<CopyOutlined />} onClick={copyExample}>Copy example</Button>
      </div>
    </div>
  </section>;
}
