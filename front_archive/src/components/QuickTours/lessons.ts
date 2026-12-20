import { RESEARCH_WORKSPACE, SPECIALIST_HUB, TASK_STUDIO } from '../../routers/pageNavigation';

export interface Beat {
  title: string;
  caption: string;
}

export interface Lesson {
  title: string;
  destination: string;
  page: string;
  steps: Beat[];
}

export const lessons = {
  model: {
    title: 'Connect a model',
    destination: '/settings', page: 'Settings',
    steps: [
      { title: 'Add a connection', caption: 'In Settings, open AI Models and choose Add model.' },
      { title: 'Choose a provider', caption: 'Sign in with a supported account or enter the provider’s API key. Then select a model.' },
      { title: 'Verify access', caption: 'Verify and save sends a small test request. It may use your quota. It does not change the default.' },
      { title: 'Set the default', caption: 'Choose Set as default on the verified model you want Specialists to use.' },
    ],
  },
  project: {
    title: 'Open your first project',
    destination: '/artifacts', page: 'Files',
    steps: [
      { title: 'Start with a folder', caption: 'In Files, choose New Folder. Each top-level folder is a separate project.' },
      { title: 'Add your data', caption: 'Drop a file onto your project folder. Check the destination before confirming the upload.' },
      { title: 'Select the project', caption: 'Return to Research Workspace. Search for your folder in Choose a project. Use Refresh if it is new.' },
      { title: 'Open the canvas', caption: 'Your canvas opens automatically. Use Projects to return to the overview. Opening a project never starts a Run.' },
    ],
  },
  files: {
    title: 'Find and preview a file',
    destination: '/artifacts', page: 'Files',
    steps: [
      { title: 'Narrow the list', caption: 'Type part of a project name in the filter. It searches the top level only.' },
      { title: 'Open a folder', caption: 'Click the folder to load its contents. Drop files onto the folder to upload there, or use its upload icon.' },
      { title: 'See the result', caption: 'Click a filename to open it in Preview. Use the checkbox only for selection.' },
      { title: 'Refresh just this folder', caption: 'Hover over the folder and click its circular arrow for new results. Refresh root updates only the top level.' },
    ],
  },
  specialist: {
    title: 'Build a project team',
    destination: SPECIALIST_HUB.path, page: SPECIALIST_HUB.label,
    steps: [
      { title: 'Find a Specialist', caption: 'Specialist Hub holds reusable profiles. If a suitable one already exists, skip to Add Specialist.' },
      { title: 'Describe the role', caption: 'For a new profile, fill in the name, type and role in Identity / SOUL.md. Choose Create.' },
      { title: 'Add Specialist', caption: 'Open your project canvas and choose Add Specialist. Find the saved profile and select Add.' },
      { title: 'Start a chat', caption: 'Use Chat on the project’s Specialist. Describe the question, input files and deliverable you want.' },
    ],
  },
  manage: {
    title: 'Configure a Specialist',
    destination: SPECIALIST_HUB.path, page: SPECIALIST_HUB.label,
    steps: [
      { title: 'Open the profile', caption: 'In Specialist Hub, search for a reusable profile and choose Edit on its card.' },
      { title: 'Give it a role', caption: 'Set the role in SOUL.md and environment notes in TOOLS.md. Review Skills, then save the profile.' },
      { title: 'Check the environment', caption: 'Use Manage to ask which packages are installed. Editing TOOLS.md alone does not install packages.' },
      { title: 'Keep package changes', caption: 'If the environment changed, verify the packages first. Use Save Snapshot in Manage to keep them.' },
    ],
  },
  run: {
    title: 'From chat to a Run',
    destination: RESEARCH_WORKSPACE.path, page: 'Workspace',
    steps: [
      { title: 'Ask for a plan', caption: 'Choose a Specialist in the message bar and ask for a task plan. A saved plan waits for your approval.' },
      { title: 'Check the task card', caption: 'Double-click the card and check inputs and expected outputs under Plan. Use Edit to correct the plan before starting.' },
      { title: 'Start the Run', caption: 'Click Run only when the plan is ready. Tool Calls shows what the Specialist is doing.' },
      { title: 'Pause or continue', caption: 'Pause waits for a safe point. Continue restarts the same Run; Resume is for interrupted work.' },
    ],
  },
  results: {
    title: 'Find and share results',
    destination: RESEARCH_WORKSPACE.path, page: 'Workspace',
    steps: [
      { title: 'Follow the inputs', caption: 'Select a task card. The moving arrows show direct input sources and which tasks use its results.' },
      { title: 'Find the output', caption: 'Select View results on a completed task. Open a figure or expand All files to browse the folder.' },
      { title: 'Preview the file', caption: 'Select a figure to preview it. Close the preview to return to the file list.' },
      { title: 'Reuse the exact path', caption: 'Use the copy icon beside the file. Paste its path into Specialist Chat to request a change.' },
    ],
  },
  studio: {
    title: 'Refine a figure safely',
    destination: TASK_STUDIO.path, page: TASK_STUDIO.label,
    steps: [
      { title: 'Choose the original', caption: 'Open Studio, select your project and choose Open figure.' },
      { title: 'Make an isolated edit', caption: 'Pick the original PDF or image and choose Open in Studio. Project sources remain read-only.' },
      { title: 'Request a change', caption: 'Tell the figure editor what to change and what to keep. Send starts the edit.' },
      { title: 'Compare the result', caption: 'The new figure appears automatically. Use the download icon to save it. Your original stays unchanged.' },
    ],
  },
  compare: {
    title: 'Mark, compare and restore',
    destination: TASK_STUDIO.path, page: TASK_STUDIO.label,
    steps: [
      { title: 'Mark the area', caption: 'Open a Studio edit. Zoom in if needed, then drag across the part of the figure you want to change.' },
      { title: 'Describe the change', caption: 'Check the selected page. Ask for a specific change, say what must stay the same, then choose Send.' },
      { title: 'Compare both versions', caption: 'After the edit, choose Compare and select the revised figure. Check the labels and values against the original.' },
      { title: 'Return to an earlier version', caption: 'Choose More options → Edit history. Restore before this turn goes back to the selected point without changing the original.' },
    ],
  },
} satisfies Record<string, Lesson>;

export type LessonId = keyof typeof lessons;
export const lessonIds = Object.keys(lessons) as LessonId[];
export const stepMs = 5000;
export const duration = (id: LessonId) => lessons[id].steps.length * stepMs;
export const stepAt = (id: LessonId, ms: number) =>
  Math.min(lessons[id].steps.length - 1, Math.floor(Math.max(0, ms) / stepMs));

export function suggestedLesson(page: string, onCanvas: boolean): LessonId {
  if (page === RESEARCH_WORKSPACE.path) return onCanvas ? 'run' : 'project';
  return lessonIds.find(id => lessons[id].destination === page) || 'model';
}
