import { configureApiClient } from "@/api/client";
import { AppShell } from "@/components/layout/AppShell";
import { JobProgressProvider } from "@/components/shared/JobProgressContext";
import { ExamAnalyticsPage } from "@/features/analytics/ExamAnalyticsPage";
import { CostsAndJobsPage } from "@/features/costs/CostsAndJobsPage";
import { DocumentsPage } from "@/features/documents/DocumentsPage";
import { ExamOverviewPage } from "@/features/exams/ExamOverviewPage";
import { ExamsDashboardPage } from "@/features/exams/ExamsDashboardPage";
import { PastQuestionsPage } from "@/features/past-questions/PastQuestionsPage";
import { SimulationConfiguratorPage } from "@/features/simulations/SimulationConfiguratorPage";
import { SimulationPlayerPage } from "@/features/simulations/SimulationPlayerPage";
import { SimulationReviewPage } from "@/features/simulations/SimulationReviewPage";
import { SyllabusPage } from "@/features/syllabus/SyllabusPage";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type JSX, useState } from "react";
import { BrowserRouter, Route, Routes } from "react-router";

configureApiClient();

/**
 * Canonical React Router v7 route map matching Section 5.1 of
 * ``docs/specs/04-api-and-frontend-contract.md``.
 *
 * Exported separately from {@link App} so Vitest/RTL suites can mount routes inside
 * ``MemoryRouter`` without touching ``window.history``.
 *
 * @returns {JSX.Element} Configured ``Routes`` hierarchy wrapped by {@link AppShell}.
 */
export function AppRoutes(): JSX.Element {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/" element={<ExamsDashboardPage />} />
        <Route path="/exams/:examId" element={<ExamOverviewPage />} />
        <Route path="/exams/:examId/syllabus" element={<SyllabusPage />} />
        <Route path="/exams/:examId/documents" element={<DocumentsPage />} />
        <Route path="/exams/:examId/past-questions" element={<PastQuestionsPage />} />
        <Route path="/exams/:examId/simulations/new" element={<SimulationConfiguratorPage />} />
        <Route path="/simulations/:simulationId/take" element={<SimulationPlayerPage />} />
        <Route path="/simulations/:simulationId/review" element={<SimulationReviewPage />} />
        <Route path="/exams/:examId/analytics" element={<ExamAnalyticsPage />} />
        <Route path="/costs" element={<CostsAndJobsPage />} />
      </Route>
    </Routes>
  );
}

/**
 * Root React application component providing TanStack Query, React Router v7, and global job state.
 *
 * @returns {JSX.Element} Mounted Scholia SPA.
 */
export function App(): JSX.Element {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: false,
            refetchOnWindowFocus: false,
          },
        },
      }),
  );

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <JobProgressProvider>
          <AppRoutes />
        </JobProgressProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
