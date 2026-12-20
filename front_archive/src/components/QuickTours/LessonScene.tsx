import React from 'react';
import type { LessonId } from './lessons';

type Step = { step: number };

function Box({ x, y, w, h, fill = '#fff', line = '#d6e1ed' }: {
  x: number; y: number; w: number; h: number; fill?: string; line?: string;
}) {
  return <rect x={x} y={y} width={w} height={h} fill={fill} stroke={line} rx={9} />;
}

function Label({ x, y, children, muted = false }: {
  x: number; y: number; children: React.ReactNode; muted?: boolean;
}) {
  return <text x={x} y={y} fontSize={muted ? 14 : 16} fontWeight={muted ? 450 : 620}
    fill={muted ? '#52677f' : '#152842'}>{children}</text>;
}

// The pointer and focus ring share the target's coordinate system even on a small screen.
function Target({ x, y, w, children }: { x: number; y: number; w: number; children: React.ReactNode }) {
  return <g transform={`translate(${x} ${y})`}>
    <rect x={-4} y={-4} width={w + 8} height={44} rx={12} fill="#b8d5ff" opacity=".65" />
    <rect width={w} height={36} rx={9} fill="#235bdb" />
    <text x={w / 2} y={23} textAnchor="middle" fontWeight={600} fontSize={15} fill="#fff">{children}</text>
    <g transform={`translate(${w - 12} 25)`}>
      <circle className="tour-ring" r="12" stroke="#2d6cff" strokeWidth="2" fill="none" />
      <path className="tour-pointer" d="M0 0 L2 24 L8 18 L13 28 L18 25 L13 16 L22 15 Z"
        fill="#10254c" stroke="white" strokeWidth="2" strokeLinejoin="round" />
    </g>
  </g>;
}

function Chart({ x, y, refined = false }: { x: number; y: number; refined?: boolean }) {
  return <g transform={`translate(${x} ${y})`}>
    <path d="M0 0 V104 H180" fill="none" stroke="#9baabd" strokeWidth={1.4} />
    {[44, 71, 57, 97].map((height, i) => <rect key={i} x={14 + i * 42} y={104 - height}
      width={24} height={height} rx={3} fill={refined ? (i % 2 ? '#047d78' : '#f3a441') : '#789fea'} />)}
    <Label x={35} y={125} muted>Groups A–D</Label>
  </g>;
}

function Model({ step }: Step) {
  if (step === 0 || step === 3) return <>
    <Label x={54} y={104}>AI Models</Label>
    <Box x={52} y={154} w={436} h={73} />
    <Label x={70} y={184}>{step === 0 ? 'Default model' : 'Example model'}</Label>
    <Label x={70} y={208} muted>{step === 0 ? 'Not configured' : '✓  Verified'}</Label>
    {step === 0 ? <Target x={352} y={81} w={136}>+  Add model</Target>
      : <Target x={320} y={173} w={149}>Set as default</Target>}
  </>;
  return <>
    <Label x={54} y={99}>Add model</Label>
    <Label x={54} y={145} muted>Connection</Label>
    <Box x={192} y={119} w={296} h={38} />
    <Label x={210} y={144}>Provider API key</Label>
    <Label x={54} y={192} muted>Model</Label>
    <Box x={192} y={166} w={296} h={38} />
    <Label x={210} y={191} muted>Example model</Label>
    {step === 1 ? <Target x={192} y={120} w={296}>Provider API key  ▾</Target>
      : <Target x={326} y={220} w={162}>Verify and save</Target>}
  </>;
}

function Project({ step }: Step) {
  if (step < 2) return <>
    <Label x={55} y={105}>Files</Label>
    <Box x={52} y={137} w={436} h={95} fill="#f5f9ff" />
    {step === 0 ? <>
      <Label x={77} y={191} muted>No project folders yet</Label>
      <Target x={340} y={81} w={148}>+  New Folder</Target>
    </> : <>
      <path d="M75 166h18l6 7h24v32H75z" fill="#ffbf54" />
      <Label x={139} y={192}>Study A</Label>
      <path d="M292 186H230l8-8m-8 8 8 8" stroke="#3266d8" fill="none" strokeWidth={2} />
      <Target x={307} y={168} w={146}>survey.csv</Target>
    </>}
  </>;
  return step === 2 ? <>
    <Label x={55} y={102}>Workspace</Label>
    <Box x={52} y={131} w={436} h={39} />
    <Target x={52} y={132} w={220}>Choose a project   ▾</Target>
    <Label x={68} y={204}>Study A</Label>
  </> : <>
    <Target x={52} y={89} w={125}>‹ Projects</Target>
    <Label x={199} y={114}>Study A</Label>
    <Box x={52} y={144} w={436} h={112} fill="#f6f9fc" />
    <Label x={160} y={183}>Plan a task with a Specialist</Label>
    <Label x={201} y={223} muted>+ Add Specialist</Label>
  </>;
}

function Specialist({ step }: Step) {
  return <>
    <Label x={54} y={102}>{['Specialist Hub', 'Identity / SOUL.md', 'Add Specialist from Specialist Hub', 'Project team'][step]}</Label>
    <Box x={52} y={133} w={436} h={101} />
    <circle cx={95} cy={183} r={25} fill="#def6ef" />
    <text x={95} y={190} textAnchor="middle" fontWeight="bold" fontSize={19} fill="#117662">A</text>
    <Label x={136} y={171}>Alex</Label>
    <Label x={136} y={196} muted>{step === 1 ? 'Type: analyst' : 'Data analyst'}</Label>
    {step === 1 && <Label x={136} y={217} muted>Check inputs before plotting.</Label>}
    {step === 0 ? <Target x={317} y={79} w={171}>+  New Specialist</Target>
      : <Target x={372} y={165} w={96}>{['', 'Create', 'Add', 'Chat'][step]}</Target>}
  </>;
}

function Run({ step }: Step) {
  if (step === 0) return <>
    <Label x={54} y={103}>Specialist Chat | Alex</Label>
    <Box x={52} y={127} w={436} h={78} fill="#f1f6ff" />
    <Label x={73} y={158}>Plan a chart of totals by group</Label>
    <Label x={73} y={182}>from survey.csv. Export a PDF.</Label>
    <Target x={385} y={218} w={103}>Send</Target>
  </>;
  return <>
    <Box x={49} y={82} w={220} h={173} fill="#f2f7ff" line="#8bb7ff" />
    <Label x={67} y={112}>T001 · Group totals</Label>
    <Label x={67} y={139} muted>{step === 3 ? 'Paused' : 'Awaiting confirmation'}</Label>
    <Label x={67} y={172} muted>Alex   ·   v1</Label>
    <Label x={299} y={115}>Task details</Label>
    <Label x={299} y={151} muted>Input</Label>
    <Label x={299} y={174}>survey.csv</Label>
    <Label x={299} y={209} muted>Expected outputs</Label>
    <Label x={299} y={232}>totals.pdf</Label>
    {step === 2 && <Label x={174} y={222} muted>Edit</Label>}
    <Target x={68} y={198} w={step === 2 ? 82 : 125}>{['', 'Double-click', 'Run', 'Continue'][step]}</Target>
  </>;
}

function Results({ step }: Step) {
  if (step === 0) return <>
    <path d="M108 170H430" stroke="#6e96df" strokeWidth="2" />
    <path d="M170 165l5 5-5 5M366 165l5 5-5 5" stroke="#235bdb" strokeWidth="3" fill="none" />
    {['Inputs', 'Chart', 'Report'].map((name, i) => <g key={name}>
      <Box x={43 + i * 171} y={120} w={112} h={100} fill="#f0faf6" line="#74caab" />
      <Label x={56 + i * 171} y={148} muted>T00{i + 1}</Label>
      <Label x={56 + i * 171} y={191}>{name}</Label>
    </g>)}
    <Target x={223} y={166} w={94}>Chart</Target>
  </>;
  if (step === 2) return <>
    <Chart x={99} y={103} />
    <Label x={333} y={123}>totals.pdf</Label>
    <Label x={333} y={148} muted>File Preview</Label>
    <Target x={332} y={177} w={112}>Close</Target>
  </>;
  return <>
    <Label x={55} y={104}>Task details</Label>
    <Label x={55} y={137} muted>Results · All files</Label>
    <Box x={53} y={153} w={435} h={89} fill="#f6f9fc" />
    <Label x={70} y={181}>⌄  figures/</Label>
    <Label x={93} y={220}>totals.pdf</Label>
    {step === 1 ? <Target x={326} y={81} w={162}>View results</Target>
      : <Target x={336} y={193} w={130}>⧉  Copy path</Target>}
  </>;
}

function Studio({ step }: Step) {
  return <>
    <Label x={54} y={97}>{step === 3 ? 'Edited' : 'Study A'}</Label>
    <Label x={54} y={123} muted>{step === 3 ? 'totals_v2.pdf' : 'Original'}</Label>
    <Box x={52} y={143} w={205} h={43} />
    <Label x={70} y={170}>{step === 3 ? 'Original: totals.pdf' : 'totals.pdf'}</Label>
    <Chart x={302} y={105} refined={step === 3} />
    {step === 2 ? <>
      <Label x={304} y={87} muted>Use teal and gold.</Label>
      <Target x={52} y={209} w={99}>Send</Target>
    </> : <Target x={52} y={209} w={205}>
      {['+  Open figure', 'Open in Studio', '', 'Download'][step]}
    </Target>}
  </>;
}

function Files({ step }: Step) {
  return <>
    <Label x={48} y={98}>Directory</Label>
    {step === 0 ? <Target x={48} y={115} w={180}>Study A</Target>
      : <><Box x={48} y={112} w={180} h={32} /><Label x={61} y={133} muted>Study A</Label></>}
    {step === 1 ? <Target x={48} y={161} w={180}>▸  Study A</Target>
      : <Label x={52} y={185}>{step === 0 ? '▸' : '▾'}  Study A</Label>}
    {step === 3 && <Target x={153} y={161} w={85}>↻</Target>}
    {step === 2 ? <Target x={68} y={207} w={160}>totals.pdf</Target>
      : step > 1 && <Label x={72} y={230} muted>totals.pdf</Label>}
    <path d="M256 68V277" stroke="#dae5f1" />
    <Label x={283} y={98}>Preview</Label>
    {step >= 2 ? <Chart x={289} y={118} /> : <Label x={284} y={184} muted>Select a file</Label>}
  </>;
}

function Manage({ step }: Step) {
  const labels = ['Edit', 'Save', 'Manage', 'Save Snapshot'];
  return <>
    <Box x={54} y={89} w={430} h={165} fill="#f6faff" />
    <Label x={76} y={119}>{['Robin', 'Edit Specialist · Robin', 'Robin', 'Manage · Robin'][step]}</Label>
    <Label x={76} y={154} muted>{['Reusable profile', 'SOUL.md    /    TOOLS.md    /    Skills', 'Environment and packages', 'Package check passed'][step]}</Label>
    {step === 1 && <Label x={76} y={182} muted>Role: Data analyst</Label>}
    {step === 3 && <Label x={76} y={220}>Environment changed</Label>}
    <Target x={296} y={197} w={165}>{labels[step]}</Target>
  </>;
}

function Compare({ step }: Step) {
  if (step === 2) return <>
    <Target x={195} y={81} w={145}>Compare</Target>
    <Chart x={58} y={127} />
    <Chart x={302} y={127} refined />
    <Label x={58} y={109}>Original</Label>
    <Label x={406} y={109}>Edited</Label>
  </>;
  if (step === 3) return <>
    <Label x={55} y={102}>Edit history</Label>
    <Box x={53} y={121} w={430} h={130} fill="#f6faff" />
    <Label x={75} y={154}>Updated bar colors</Label>
    <Label x={75} y={182} muted>Studio files only</Label>
    <Target x={245} y={195} w={218}>Restore before this turn</Target>
  </>;
  return <>
    <Label x={53} y={101}>Original · read-only</Label>
    <Chart x={55} y={127} />
    <rect x={146} y={121} width={81} height={109} fill="#2e73ec" fillOpacity=".09"
      stroke="#2866df" strokeWidth="2" strokeDasharray="5 3" />
    {step === 0 ? <>
      <Label x={284} y={133}>Drag to mark an area</Label>
      <Target x={280} y={160} w={120}>150%</Target>
    </> : <>
      <Label x={275} y={122} muted>Selected area · page 1</Label>
      <Label x={275} y={152}>Use teal and gold.</Label>
      <Label x={275} y={176}>Keep all values.</Label>
      <Target x={279} y={202} w={115}>Send</Target>
    </>}
  </>;
}

const scenes = {
  model: Model, project: Project, files: Files, specialist: Specialist, manage: Manage,
  run: Run, results: Results, studio: Studio, compare: Compare,
};

export default function LessonScene({ lesson, step }: { lesson: LessonId; step: number }) {
  const Scene = scenes[lesson];
  return <svg className="tour-scene" viewBox="0 0 540 300" aria-hidden="true" focusable="false">
    <Box x={24} y={19} w={492} h={260} line="#c3d2e7" />
    <circle cx={47} cy={44} r={5} fill="#3069e6" />
    <circle cx={61} cy={44} r={5} fill="#1aab9a" />
    <Label x={78} y={49}>BioGPT</Label>
    <text x={488} y={48} textAnchor="end" fontSize={12} fontWeight={650} letterSpacing="1.5" fill="#5a7192">
      DEMO   /   {String(step + 1).padStart(2, '0')}
    </text>
    <path d="M24 66H516" stroke="#e2e9f3" />
    <Scene key={lesson + step} step={step} />
  </svg>;
}
