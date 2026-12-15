export const filesHelp = {
  'files.directory': [
    'Browse project files',
    'Open a folder to load its contents. Click a filename to preview it. Use checkboxes only to select items for deletion.',
  ],
  'files.newRoot': [
    'Create a project folder',
    'Name a top-level folder, then drop your data onto it. Open the same folder in Workspace to start a project.',
  ],
  'files.uploadRoot': [
    'Upload to the top level',
    'This uploads outside your projects, even if a folder is selected. To add project data, drop files onto that folder instead.',
  ],
  'files.filter': [
    'Find a project',
    'Search project names, collections and top-level files. This does not search inside folders. Typing clears checked items.',
  ],
  'files.collapse': [
    'Close all folders',
    'Collapse the directory without changing any files. Checked items may still be selected. Use Clear to uncheck them.',
  ],
  'files.refreshRoot': [
    'Reload the top level',
    'Use this after adding a project. To find new files inside a folder, use the refresh arrow on that folder instead.',
  ],
  'files.deleteSelected': [
    'Review checked items',
    'Deleting a checked folder also removes hidden files and files you have not loaded. Use Clear to start your selection over.',
  ],
  'files.refreshFolder': [
    'Reload this folder',
    'Open this folder and fetch its latest contents. Try this if a new result is missing or the last request failed.',
  ],
  'files.uploadHere': [
    'Add files here',
    'Choose files or drop them onto the folder. Check the destination before confirming: matching names may replace existing files.',
  ],
  'files.newSubfolder': [
    'Create a subfolder',
    'Add a folder here, such as inputs for raw data. Use New Folder above the directory to start a separate project.',
  ],
  'files.rename': [
    'Rename this item',
    'Enter a new name, not a path. Keep the file extension. Check scripts that refer to the old name.',
  ],
  'files.deleteFolder': [
    'Delete this folder',
    'Check the name before confirming. This removes the entire folder and its contents, not just the visible files.',
  ],
  'files.deleteFile': [
    'Delete this file',
    'Confirm only if the file is no longer needed. Tasks or scripts that use this path may stop working.',
  ],
  'files.resize': [
    'Adjust preview space',
    'Drag left to widen the preview or right to see longer filenames.',
  ],
  'files.preview': [
    'Preview a file',
    'Click a filename in Directory. Large tables may show only a sample. Download the file for the complete data.',
  ],
  'files.download': [
    'Download the saved file',
    'Save a copy to your device. Unsaved edits in the preview are not included.',
  ],
  'files.notes': [
    'Explain this dataset',
    'Record column meanings, units and exclusions. Specialists may use your notes to interpret the file.',
  ],
  'files.figNotes': [
    'Document this figure',
    'Add the source data, plotting script and what the labels mean. These notes do not redraw the image.',
  ],
  'files.saveNotes': [
    'Save notes for this file',
    'Update the notes without changing the file contents. Save before switching files.',
  ],
  'files.expand': [
    'Read the notebook',
    'Open a larger read-only view of notebook cells and saved outputs. Code will not run.',
  ],
  'files.docxEdit': [
    'Edit document text',
    'Download a copy first. Saving rebuilds the document from text, so images, tables and formatting may be lost.',
  ],
  'files.docxSave': [
    'Replace the DOCX',
    'Save text as plain paragraphs at the same path. This can remove images, tables and styles. Download the original first.',
  ],
  'files.resetZoom': [
    'Reset PDF zoom',
    'Click the percentage to return to 125%. Zoom affects the preview only.',
  ],
  'files.pdfEdit': [
    'Add text to a PDF',
    'Place text over a page. Saving changes this file. For a separate figure revision that leaves the original intact, use Studio.',
  ],
  'files.pdfAdd': [
    'Queue a text overlay',
    'Enter text, choose a page and position, then click Add Text. Check the list of overlays before saving.',
  ],
  'files.pdfPosition': [
    'Position the text',
    'Set X in points from the left and Y from the top of the page. Increasing Y moves text down.',
  ],
  'files.pdfCancel': [
    'Discard queued overlays',
    'Exit the editor and clear all pending text overlays without changing the saved PDF.',
  ],
  'files.pdfSave': [
    'Replace the PDF',
    'Only queued overlays are written to this file. Click Add Text first if you still have text in the box.',
  ],

  'studio.picker': [
    'Choose a project',
    'Search for a project or expand a collection. Select the project that contains your original figure.',
  ],
  'studio.readOnly': [
    'Keep the original intact',
    'Studio reads your project data and code. Changes go into a separate studio/ folder for each edit task.',
  ],
  'studio.new': [
    'Start a figure edit',
    'Choose a project first. Pick a PDF or image, then open it in Studio and describe the changes you want.',
  ],
  'studio.openTask': [
    'Reopen a figure edit',
    'View the conversation, source and edited files. Switching tasks clears any unsent request and selected area.',
  ],
  'studio.sources': [
    'Trace the original figure',
    'Check the project paths used as references for this edit. These source files stay read-only in Studio.',
  ],
  'studio.outputs': [
    'Find edited files',
    'Select a figure to preview it in Edited or Compare view. Select another file, such as a script, to download it.',
  ],
  'studio.history': [
    'Review earlier edits',
    'Expand a turn to inspect its file changes and tool calls. Use a saved snapshot to restore that turn’s starting files.',
  ],
  'studio.env': [
    'Review software changes',
    'Check installed packages and whether they load. Save an image to reuse this setup in future containers.',
  ],
  'studio.delete': [
    'Remove this edit task',
    'Confirmation removes the task and its container. Files and saved images remain, but unsaved package changes are lost.',
  ],
  'studio.mode': [
    'Compare versions',
    'Choose Original, Edited or Compare to view both side by side. Changing views does not replace any files.',
  ],
  'studio.output': [
    'Show another edited figure',
    'Choose a Studio output to display in Edited or Compare view. The original stays the same.',
  ],
  'studio.download': [
    'Download this figure',
    'Save the PDF or image shown in this panel, not a screenshot of the preview. Check the panel label for the version.',
  ],
  'studio.previous': [
    'Previous page',
    'Go back one page in this panel. Each side of Compare has its own page controls.',
  ],
  'studio.next': [
    'Next page',
    'Move forward in a multi-page PDF. In Compare, set both panels to the same page to check changes.',
  ],
  'studio.zoom': [
    'Zoom this preview',
    'Enlarge a label or zoom out to see the layout. This setting does not change the exported figure.',
  ],
  'studio.region': [
    'Mark a detail',
    'Drag a box on the figure, then describe what should change there. The page and area accompany your next request.',
  ],
  'studio.editor': [
    'Direct the figure editor',
    'Describe what to change and what to keep. For example: Move the legend below the plot and keep all colors.',
  ],
  'studio.calls': [
    'Inspect the latest steps',
    'Expand a tool call to review what the editor tried and its result. See Edit history for earlier turns.',
  ],
  'studio.log': [
    'Read the execution log',
    'Check messages from the latest editing attempt for warnings or errors if an output is missing.',
  ],
  'studio.clearArea': [
    'Send a request without this area',
    'Remove the selection with the close icon, or drag another box on the preview to replace it.',
  ],
  'studio.request': [
    'Describe the revision',
    'Ask for a specific change, such as larger axis labels. Enter sends your request. Shift+Enter starts a new line.',
  ],
  'studio.send': [
    'Start an edit',
    'Send your instructions and any selected area to the editor. Wait for this turn to finish before sending another request.',
  ],
  'studio.stop': [
    'Stop the current edit',
    'Request a stop and wait for the status to update. Stopping is not an undo. Check Edit history to restore files.',
  ],
  'studio.up': [
    'Browse the parent folder',
    'Go up one level. Start here if your original figure is outside outputs/.',
  ],
  'studio.path': [
    'Current project folder',
    'This path is relative to the selected project. Open a folder below to look inside it.',
  ],
  'studio.refresh': [
    'Refresh the source list',
    'Reload this folder after a new figure is published. Select the source file again after refreshing.',
  ],
  'studio.folder': [
    'Look inside this folder',
    'Open a project folder to find the original figure. Task results are usually under outputs/.',
  ],
  'studio.figure': [
    'Choose the original',
    'Select this figure, check its path and edit task name, then choose Open in Studio.',
  ],
  'studio.unsupported': [
    'Choose a figure instead',
    'Only PDF, PNG, JPEG and TIFF files can start an edit. Mention related scripts or data in the conversation.',
  ],
  'studio.name': [
    'Name this revision',
    'Use a descriptive task name such as Figure 2, larger labels. This does not rename the original file.',
  ],
  'studio.isolated': [
    'Choose a starting environment',
    'If a Specialist made the figure, try its environment for matching packages. Studio works in an isolated copy.',
  ],
  'studio.saveImage': [
    'Keep a separate environment',
    'Save verified packages in a new container image. The source image is preserved. Figure files are not included.',
  ],
  'studio.overwrite': [
    'Replace the source image',
    'After confirmation, future containers use the updated image. A backup is kept. Choose Save as new image to avoid replacing it.',
  ],
  'studio.restore': [
    'Restore an earlier version',
    'Return Studio files to the start of this turn, not its end. Current files are backed up first. Workspace results stay unchanged.',
  ],
} as const;
