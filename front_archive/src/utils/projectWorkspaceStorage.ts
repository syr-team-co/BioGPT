export const PROJECT_WORKSPACE_FOLDER_KEY = 'project_workspace_current_folder';
export const LEGACY_BIOLAB_FOLDER_KEY = 'biolab_current_folder';

export const readProjectWorkspaceFolder = (): string => {
  if (typeof window === 'undefined') return '';
  try {
    return (
      window.localStorage.getItem(PROJECT_WORKSPACE_FOLDER_KEY)
      || window.localStorage.getItem(LEGACY_BIOLAB_FOLDER_KEY)
      || ''
    );
  } catch {
    return '';
  }
};

export const writeProjectWorkspaceFolder = (folder: string): void => {
  if (typeof window === 'undefined') return;
  try {
    if (!folder) {
      window.localStorage.removeItem(PROJECT_WORKSPACE_FOLDER_KEY);
      window.localStorage.removeItem(LEGACY_BIOLAB_FOLDER_KEY);
      return;
    }
    window.localStorage.setItem(PROJECT_WORKSPACE_FOLDER_KEY, folder);
    // Keep old builds and backend-oriented screens functional during migration.
    window.localStorage.setItem(LEGACY_BIOLAB_FOLDER_KEY, folder);
  } catch {
    // Storage is a convenience; the active React state remains authoritative.
  }
};
