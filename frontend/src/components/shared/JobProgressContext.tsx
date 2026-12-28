import { type JSX, type ReactNode, createContext, useCallback, useContext, useState } from "react";

/**
 * Shared state and controls for the global asynchronous {@link JobProgressDrawer}.
 */
export interface JobProgressContextValue {
  /**
   * Currently selected/observed background job UUID, or ``null`` if none selected.
   */
  activeJobId: string | null;
  /**
   * Whether the global job progress drawer is currently visible.
   */
  isDrawerOpen: boolean;
  /**
   * Start tracking a specific ``jobId`` and open the progress drawer immediately.
   *
   * @param {string} jobId - Background job UUID returned by a ``202 Accepted`` endpoint.
   */
  trackJob: (jobId: string) => void;
  /**
   * Open the progress drawer without changing the selected job.
   */
  openDrawer: () => void;
  /**
   * Close the progress drawer while preserving background tracking.
   */
  closeDrawer: () => void;
}

const JobProgressContext = createContext<JobProgressContextValue | null>(null);

/**
 * Props accepted by {@link JobProgressProvider}.
 */
export interface JobProgressProviderProps {
  children: ReactNode;
  /**
   * Optional initial job UUID to track immediately (useful for stories and tests).
   */
  initialJobId?: string | null;
  /**
   * Optional initial drawer visibility state.
   */
  initialOpen?: boolean;
}

/**
 * Provide global background-job tracking state across all Scholia routes.
 *
 * @param {JobProgressProviderProps} props - Provider children and optional initial state.
 * @returns {JSX.Element} Context provider wrapping the application tree.
 */
export function JobProgressProvider({
  children,
  initialJobId = null,
  initialOpen = false,
}: JobProgressProviderProps): JSX.Element {
  const [activeJobId, setActiveJobId] = useState<string | null>(initialJobId);
  const [isDrawerOpen, setIsDrawerOpen] = useState<boolean>(initialOpen);

  const trackJob = useCallback((jobId: string) => {
    setActiveJobId(jobId);
    setIsDrawerOpen(true);
  }, []);

  const openDrawer = useCallback(() => {
    setIsDrawerOpen(true);
  }, []);

  const closeDrawer = useCallback(() => {
    setIsDrawerOpen(false);
  }, []);

  return (
    <JobProgressContext.Provider
      value={{
        activeJobId,
        isDrawerOpen,
        trackJob,
        openDrawer,
        closeDrawer,
      }}
    >
      {children}
    </JobProgressContext.Provider>
  );
}

/**
 * Consume the global background job drawer controls from any descendant component.
 *
 * @returns {JobProgressContextValue} Active job ID, drawer visibility, and tracking actions.
 * @throws {Error} If invoked outside a {@link JobProgressProvider}.
 */
export function useJobProgress(): JobProgressContextValue {
  const ctx = useContext(JobProgressContext);
  if (!ctx) {
    throw new Error("useJobProgress must be used within a JobProgressProvider.");
  }
  return ctx;
}
