import { useCallback, useState } from 'react';
import { message } from 'antd';
import type { LongTermGoalItem, LongTermGoalPayload } from '../BioLabTypes';

const normalizeLongTermGoals = (items: any): LongTermGoalItem[] => {
  if (!Array.isArray(items)) return [];
  const next: LongTermGoalItem[] = [];
  const seen = new Set<string>();
  items.forEach((item, idx) => {
    const textRaw = typeof item?.text === 'string' ? item.text.trim() : '';
    if (!textRaw) return;
    const text = textRaw.replace(/\s+/g, ' ').slice(0, 300);
    const dedupKey = text.toLowerCase();
    if (seen.has(dedupKey)) return;
    seen.add(dedupKey);
    const idRaw = typeof item?.id === 'string' && item.id.trim()
      ? item.id.trim()
      : `goal_${idx + 1}`;
    next.push({
      id: idRaw,
      text,
      completed: Boolean(item?.completed),
    });
  });
  return next;
};

export const useLongTermGoals = (
  apiBaseUrl: string,
  currentFolder: string,
) => {
  const [longTermGoals, setLongTermGoals] = useState<LongTermGoalItem[]>([]);
  const [goalsLoading, setGoalsLoading] = useState(false);
  const [goalsSaving, setGoalsSaving] = useState(false);
  const [newGoalInput, setNewGoalInput] = useState('');
  const [goalUpdatedAt, setGoalUpdatedAt] = useState('');

  const loadLongTermGoals = useCallback(async (folderPath: string) => {
    if (!folderPath) {
      setLongTermGoals([]);
      setGoalUpdatedAt('');
      return;
    }
    setGoalsLoading(true);
    try {
      const res = await fetch(`${apiBaseUrl}/api/biolab/long_term_goals?folder=${encodeURIComponent(folderPath)}`);
      const data = await res.json();
      if (data?.code === 200) {
        const payload: LongTermGoalPayload = data?.data || { goals: [] };
        setLongTermGoals(normalizeLongTermGoals(payload.goals));
        setGoalUpdatedAt(typeof payload.updated_at === 'string' ? payload.updated_at : '');
      } else {
        setLongTermGoals([]);
        setGoalUpdatedAt('');
      }
    } catch (error) {
      console.error('Failed to load long-term goals', error);
      setLongTermGoals([]);
      setGoalUpdatedAt('');
    } finally {
      setGoalsLoading(false);
    }
  }, [apiBaseUrl]);

  const persistLongTermGoals = useCallback(async (nextGoals: LongTermGoalItem[], silent = false, trackSaving = true): Promise<boolean> => {
    if (!currentFolder) return false;
    const normalizedGoals = normalizeLongTermGoals(nextGoals);
    if (trackSaving) setGoalsSaving(true);
    try {
      const res = await fetch(`${apiBaseUrl}/api/biolab/long_term_goals`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          folder: currentFolder,
          goals: normalizedGoals,
        }),
      });
      const data = await res.json();
      if (data?.code !== 200) {
        throw new Error(data?.msg || 'Failed to save long-term goals.');
      }
      const payload: LongTermGoalPayload = data?.data || { goals: normalizedGoals };
      setLongTermGoals(normalizeLongTermGoals(payload.goals));
      setGoalUpdatedAt(typeof payload.updated_at === 'string' ? payload.updated_at : '');
      if (!silent) {
        message.success('Long-term goals updated.');
      }
      return true;
    } catch (error) {
      console.error('Failed to save long-term goals', error);
      if (!silent) {
        message.error('Failed to update long-term goals.');
      }
      return false;
    } finally {
      if (trackSaving) setGoalsSaving(false);
    }
  }, [apiBaseUrl, currentFolder]);

  const addLongTermGoalText = useCallback(async (rawText: string, clearInput = false) => {
    const text = String(rawText || '').trim().replace(/\s+/g, ' ').slice(0, 300);
    if (!text || !currentFolder) return false;
    const exists = longTermGoals.some((goal) => goal.text.trim().toLowerCase() === text.toLowerCase());
    if (exists) {
      message.info('Goal already exists.');
      if (clearInput) setNewGoalInput('');
      return false;
    }
    const previousGoals = longTermGoals;
    const next = [
      ...longTermGoals,
      {
        id: `goal_${Date.now()}`,
        text,
        completed: false,
      },
    ];
    setLongTermGoals(next);
    if (clearInput) setNewGoalInput('');
    message.success('Long-term goal added.');
    void persistLongTermGoals(next, true, false).then((ok) => {
      if (!ok) {
        setLongTermGoals(previousGoals);
        message.error('Goal added locally, but server save failed. Reverted.');
      }
    });
    return true;
  }, [currentFolder, longTermGoals, persistLongTermGoals]);

  const handleAddLongTermGoal = useCallback(async () => {
    await addLongTermGoalText(newGoalInput, true);
  }, [addLongTermGoalText, newGoalInput]);

  const handleToggleLongTermGoal = useCallback(async (goalId: string, completed: boolean) => {
    const previousGoals = longTermGoals;
    const next = longTermGoals.map((goal) => (
      goal.id === goalId ? { ...goal, completed } : goal
    ));
    setLongTermGoals(next);
    if (completed) {
      const allDone = next.length > 0 && next.every((goal) => goal.completed);
      message.success(allDone ? 'All goals completed 🎉' : 'Goal completed. Nice progress.');
    }
    void persistLongTermGoals(next, true, false).then((ok) => {
      if (!ok) {
        setLongTermGoals(previousGoals);
        message.error('Goal update failed. Reverted.');
      }
    });
  }, [longTermGoals, persistLongTermGoals]);

  const handleDeleteLongTermGoal = useCallback(async (goalId: string) => {
    const next = longTermGoals.filter((goal) => goal.id !== goalId);
    await persistLongTermGoals(next, true);
  }, [longTermGoals, persistLongTermGoals]);

  const resetLongTermGoals = useCallback((clearGoals = false) => {
    setGoalsLoading(false);
    setGoalsSaving(false);
    setNewGoalInput('');
    if (clearGoals) {
      setLongTermGoals([]);
      setGoalUpdatedAt('');
    }
  }, []);

  return {
    longTermGoals,
    goalsLoading,
    goalsSaving,
    newGoalInput,
    goalUpdatedAt,
    setNewGoalInput,
    loadLongTermGoals,
    handleAddLongTermGoal,
    handleAddSuggestedGoal: addLongTermGoalText,
    handleToggleLongTermGoal,
    handleDeleteLongTermGoal,
    resetLongTermGoals,
  };
};
