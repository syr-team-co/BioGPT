export const canvasHelp = {
  'canvas.find': [
    'Find in this project',
    'Press Ctrl+K or ⌘K to find tasks and Specialists. Type at least two characters to include published files and nearby inputs. Use ↑ ↓ and Enter to open.',
  ],
  'canvas.guide': [
    'Find your next step',
    'Jump to a plan, a Run or a result without changing it. Turn off canvas hints inside Guide for a more compact view.',
  ],
  'canvas.draft': [
    'Try the example in Chat',
    'Choose a Specialist to add the example to a draft. Review it before you send; nothing runs automatically.',
  ],
  'canvas.example': [
    'Copy a sample request',
    'Paste it into Specialist Chat and adjust the files or goal. Copying does not send a message or create a task.',
  ],
  'canvas.connection': [
    "Trace data dependencies",
    "Select a task to highlight its direct inputs in blue and the tasks using its outputs in teal. Select empty canvas to clear.",
  ],
  'canvas.overview': [
    "Navigate with the minimap",
    "Drag on this map to move around the canvas. Scroll here to zoom without moving task cards.",
  ],
  'canvas.details': [
    "Open task details",
    "Double-click to keep details open. Click once to trace dependencies, or drag the card to rearrange it.",
  ],
  'canvas.inputs': [
    "Find task inputs",
    "Inspect the files and folders used by this task. Copy a path into Chat to request another analysis on the same data.",
  ],
  'canvas.issue': [
    "View issue",
    "Check the failure reason, recorded Tool Calls and any saved results before deciding whether to retry.",
  ],
  'canvas.outputs': [
    "Open task outputs",
    "Expand folders to find reports, data and scripts. Open a file to preview it, or copy its path for another task.",
  ],
  'canvas.plan': [
    "Review the task plan",
    "Check the steps and required files. Before starting, use Edit for changes and Run when ready.",
  ],
  'canvas.tools': [
    "Inspect Tool Calls",
    "Use Tools or Tool Calls on a task to see recorded operations, outputs and errors. Check the last call before retrying.",
  ],
  'canvas.team': [
    "Your project team",
    "Add a Specialist, then choose Chat to plan a task. Select this tab again to make more room for the canvas.",
  ],
  'canvas.resize': [
    "Resize the lower panel",
    "Drag this divider up for more space to read Tool Calls or down to see more of the canvas.",
  ],
  'canvas.toggle': [
    "Team and Tool Calls",
    "Show or hide the lower panel. This does not pause or cancel any tasks.",
  ],
  'canvas.run': [
    "Run this plan",
    "Check the inputs first. Selecting Run confirms the current plan and queues it for execution. Track progress in Tool Calls.",
  ],
  'canvas.edit': [
    "Edit before running",
    "Adjust steps, skills and file paths yourself. Save the plan, then select Run when ready.",
  ],
  'canvas.pause': [
    "Pause safely",
    "Request a pause without discarding progress. A tool already running may finish first. Wait for Paused, then choose Continue.",
  ],
  'canvas.continue': [
    "Continue this run",
    "Pick up the paused run with its existing plan and progress. This does not create a new run.",
  ],
  'canvas.resume': [
    "Resume after interruption",
    "Start a new run immediately from the saved checkpoint, using the same plan and prior work. No second Run click is needed.",
  ],
  'canvas.cancel': [
    "Cancel this run",
    "Stop this attempt and move its outputs to trash. The plan, prior results and installed packages stay. Pause a running task to keep progress.",
  ],
  'canvas.cancelling': [
    "Cancellation in progress",
    "Wait while execution stops and this attempt’s files are moved to trash. The same plan will be available to run again.",
  ],
  'canvas.withdraw': [
    "Withdraw a queued start",
    "Take back the start request before execution begins. Review the plan again before running.",
  ],
  'canvas.update': [
    "Update this task",
    "Open Chat for this task. Say what to change, what to keep and which files to use. Review the revised plan before running.",
  ],
  'canvas.actions': [
    "More task actions",
    "See the options for this stage. Rejecting a version and deleting the entire task have different effects.",
  ],
  'canvas.regenerate': [
    "Regenerate the plan",
    "Explain what the Specialist should change in Chat. Review the new steps and inputs before running.",
  ],
  'canvas.rejectPlan': [
    "Reject plan",
    "After confirmation, the card returns to its retained results. If there are none, the card leaves the canvas. Files stay intact.",
  ],
  'canvas.rejectResults': [
    "Reject results",
    "Review which files will move to trash and which earlier files will return. The same plan stays available to run again.",
  ],
  'canvas.delete': [
    "Delete the entire task",
    "Confirmation moves the task and all result versions to trash. Other tasks that use these files may lose their inputs.",
  ],
  'canvas.version': [
    "Switch result versions",
    "Switch between the current task and previous runs to compare results. Viewing an older version does not restore it.",
  ],
  'canvas.add': [
    "Add a Specialist",
    "Choose a saved Specialist from Specialist Hub. After adding them to this project, select Chat to describe your first task.",
  ],
  'canvas.addHere': [
    "Add to the project team",
    "Add this Specialist to the Team panel. You can add another Specialist to review the first one’s results.",
  ],
  'canvas.bindings': [
    "Conversation bindings",
    "Check which Specialist receives messages from a connected gateway. For ordinary project chat, use Chat on a team member.",
  ],
  'canvas.chat': [
    "Chat with this Specialist",
    "Describe your question, name the input files and request a deliverable. Ask for a task plan if you want a card to review.",
  ],
  'canvas.map': [
    "Explore the Project Map",
    "See what this Specialist can find about the project, its tasks and files before giving them a new assignment.",
  ],
  'canvas.sync': [
    "Sync with Specialist Hub",
    "Review the latest profile and any local changes before syncing. Wait for active work to finish first.",
  ],
  'canvas.remove': [
    "Remove from this project",
    "Confirmation removes the team assignment and conversation links. The reusable Hub profile and saved environment are kept.",
  ],
  'canvas.compose': [
    "Message a Specialist",
    "Try “Check inputs/data.csv for missing values and plan a summary table.” Enter sends; Shift+Enter adds a line.",
  ],
  'canvas.send': [
    "Send to this Specialist",
    "Send your message and attachments. If a task plan is saved, review the card and select Run to execute it.",
  ],
  'canvas.stopReply': [
    "Stop this reply",
    "Interrupt the current chat response. To pause an active task, use Pause on its card.",
  ],
  'canvas.clearChat': [
    "Clear this chat",
    "After confirmation, only this Specialist’s chat history is cleared. Tasks, files and other conversations are kept.",
  ],
  'canvas.refreshChat': [
    "Refresh chat messages",
    "Fetch this conversation again if a reply looks out of date. Your last request is not sent again.",
  ],
  'canvas.attach': [
    "Attach a file",
    "Choose an image, PDF, Word file, table or text file for this message. To reuse project data, paste its path instead.",
  ],
  'canvas.savePlan': [
    "Save the plan without starting",
    "Save this round’s plan. This does not execute any steps or change existing results. Select Run when ready.",
  ],
  'canvas.name': [
    "Choose a task name",
    "Use a short label that tells the team what this card delivers, such as “Compare sample groups”.",
  ],
  'canvas.steps': [
    "Write this round’s plan",
    "Put one step per line. State what to measure, what to compare and which result files you need.",
  ],
  'canvas.skills': [
    "Specialist skills",
    "These are reusable instructions for the Specialist. In Edit, enter one skill location per line, or leave this optional field empty.",
  ],
  'canvas.inputPaths': [
    "Connect tasks with input paths",
    "Enter one exact project file or folder path per line, not a task title. Paths to earlier results create the links between cards.",
  ],
  'canvas.expected': [
    "Expected output paths",
    "These files may not exist yet. List paths relative to this task’s result folder, such as tables/summary.csv.",
  ],
  'canvas.contract': [
    "Review the execution contract",
    "Review what must be followed and what still needs to be checked against the data before running.",
  ],
  'canvas.requirements': [
    "Set explicit requirements",
    "List one instruction per line, such as the sample group or reporting unit. Keep uncertain details in Assumptions.",
  ],
  'canvas.assumptions': [
    "List assumptions to check",
    "List uncertain details to verify against the inputs, such as which column identifies each sample.",
  ],
  'canvas.placement': [
    "Plan file changes",
    "Choose a destination or name files to replace or remove. Review the paths carefully before running this update.",
  ],
  'canvas.folder': [
    "Choose a result subfolder",
    "Use a subfolder inside this task, or leave it blank for the task folder itself.",
  ],
  'canvas.replace': [
    "Replace specific files",
    "List exact paths relative to the task folder, one per line. Existing versions are backed up when replaced.",
  ],
  'canvas.removeFiles': [
    "Remove specific files",
    "List only files to remove, one relative path per line. Removing a filename from the plan text alone does not delete it.",
  ],
  'canvas.reference': [
    "Reference material",
    "Use examples, instructions or code to guide this task. Put data for analysis in Input paths so the project can track dependencies.",
  ],
  'canvas.pasteReference': [
    "Save reference text",
    "Paste notes or example code, then choose Add pasted text. Check that the reference appears on the card before running.",
  ],
  'canvas.uploadReference': [
    "Attach to this task",
    "Choose a reference file to add directly to the plan. Uploading it does not start the task.",
  ],
  'canvas.files': [
    "Open project files",
    "Double-click a folder to expand it. Select a file to preview it, or copy its path to share in Chat.",
  ],
  'canvas.fileActions': [
    "Manage this path",
    "Move, rename or delete this item. Check which files and dependent tasks are affected before confirming.",
  ],
  'canvas.fileHistory': [
    "Review file history",
    "Inspect recent changes and check their status. Use Restore or Undo when available to recover files.",
  ],
  'canvas.refreshFiles': [
    "Refresh project files",
    "Refresh the file tree after an upload or a completed task. This does not run the task again.",
  ],
  'canvas.taskFiles': [
    "Manage task files",
    "Find the folders for this project’s tasks, restore a task from Trash or preview a merge.",
  ],
  'canvas.restoreTask': [
    "Restore a task",
    "Request recovery of the task and its folder. Check File history for progress.",
  ],
  'canvas.merge': [
    "Preview a task merge",
    "Choose the task to keep and the one to combine with it. Review conflicts and downstream inputs before confirming. Analysis is not rerun.",
  ],
  'canvas.approveFiles': [
    "Confirm file changes",
    "Check every source and destination in this preview. Confirm only if the listed changes match your intent.",
  ],
  'canvas.restore': [
    "Restore files",
    "Restore the earlier files without overwriting newer content. Check File history for the outcome.",
  ],
  'canvas.expandLogs': [
    "Expand Tool Calls",
    "Open a larger view of commands and results. Closing the expanded view does not interrupt execution.",
  ],
  'canvas.turn': [
    "Inspect this step",
    "Expand or collapse the code, output and messages for this step. This only changes the view.",
  ],
  'canvas.preview': [
    "Resize the preview",
    "Switch between a larger view and the side panel without editing the file.",
  ],
  'canvas.reloadPreview': [
    "Reload this file",
    "Fetch the selected file again after it changes or if its preview did not load. This does not rerun the task.",
  ],
} as const;
