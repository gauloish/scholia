import { formatApiErrorMessage, toApiProblemError } from "@/api/client";
import {
  createSimulationMutation,
  getExamOptions,
  getSyllabusTreeOptions,
} from "@/api/generated/@tanstack/react-query.gen";
import type { SimulationCreate, SyllabusTopicNode } from "@/api/generated/types.gen";
import { useJobProgress } from "@/components/shared/JobProgressContext";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Select } from "@/components/ui/form-controls";
import { flattenSyllabusTree } from "@/features/syllabus/syllabusTreeUtils";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, Loader2, Sparkles } from "lucide-react";
import { type FormEvent, type JSX, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

type DifficultyChoice = NonNullable<SimulationCreate["difficulty"]>;
type FormatChoice = "" | "multiple_choice" | "true_false";

interface TopicSelectorNodeProps {
  node: SyllabusTopicNode;
  examId: string;
  selectedIds: ReadonlySet<string>;
  onToggle: (topicId: string) => void;
}

function TopicSelectorNode({
  node,
  examId,
  selectedIds,
  onToggle,
}: TopicSelectorNodeProps): JSX.Element {
  const isCovered = node.total_chunk_count > 0;
  const isChecked = selectedIds.has(node.id);
  const children = node.children ?? [];

  return (
    <li className="space-y-1.5">
      <div
        className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm ${
          isCovered
            ? "border-slate-200 bg-white"
            : "border-slate-200/70 bg-slate-50/70 text-slate-400"
        }`}
        style={{ marginLeft: `${node.depth * 18}px` }}
      >
        <label
          className={`flex min-w-0 flex-1 items-center gap-2.5 ${
            isCovered ? "cursor-pointer text-slate-900" : "cursor-not-allowed text-slate-500"
          }`}
        >
          <input
            type="checkbox"
            disabled={!isCovered}
            checked={isChecked}
            onChange={() => onToggle(node.id)}
            className="h-4 w-4 rounded border-slate-300 text-slate-900 disabled:cursor-not-allowed disabled:opacity-50"
          />
          <span className="truncate">
            {node.code && (
              <span className="mr-1.5 font-mono text-xs font-semibold text-slate-600">
                {node.code}
              </span>
            )}
            <span className="font-medium">{node.title}</span>
          </span>
        </label>

        <div className="flex shrink-0 items-center gap-2">
          {isCovered ? (
            <Badge variant="success">{node.total_chunk_count} chunks</Badge>
          ) : (
            <>
              <Badge variant="warning">Sem bibliografia</Badge>
              <Link
                to={`/exams/${examId}/documents`}
                className="text-xs font-medium text-slate-700 underline underline-offset-2 hover:text-slate-900"
              >
                Enviar livro
              </Link>
            </>
          )}
        </div>
      </div>

      {children.length > 0 && (
        <ul className="space-y-1.5">
          {children.map((child) => (
            <TopicSelectorNode
              key={child.id}
              node={child}
              examId={examId}
              selectedIds={selectedIds}
              onToggle={onToggle}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

/**
 * Simulation configurator route (``/exams/:examId/simulations/new``, ``RF-09`` / ``RF-10``).
 *
 * Enforces strict bibliographic grounding visually by disabling uncovered syllabus topics
 * (``total_chunk_count === 0``) with a direct link to ``/documents``, supports pre-filling via
 * ``?topics=id1,id2`` from the analytics gap CTA, and handles ``422`` / ``429`` API responses.
 *
 * @returns {JSX.Element} Simulation configuration screen.
 */
export function SimulationConfiguratorPage(): JSX.Element {
  const { examId = "" } = useParams<{ examId: string }>();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { trackJob } = useJobProgress();
  const queryClient = useQueryClient();

  const examQuery = useQuery({
    ...getExamOptions({ path: { exam_id: examId } }),
    enabled: Boolean(examId),
  });
  const syllabusQuery = useQuery({
    ...getSyllabusTreeOptions({ path: { exam_id: examId } }),
    enabled: Boolean(examId),
  });

  const tree = syllabusQuery.data ?? [];
  const flatTopics = useMemo(() => flattenSyllabusTree(tree), [tree]);
  const coveredTopicIds = useMemo(
    () => flatTopics.filter((t) => t.total_chunk_count > 0).map((t) => t.id),
    [flatTopics],
  );

  const [title, setTitle] = useState("");
  const [selectedTopicIds, setSelectedTopicIds] = useState<string[]>([]);
  const [initializedTopics, setInitializedTopics] = useState(false);
  const [questionCount, setQuestionCount] = useState("10");
  const [questionFormat, setQuestionFormat] = useState<FormatChoice>("");
  const [difficulty, setDifficulty] = useState<DifficultyChoice>("mixed");
  const [usePastExamStyle, setUsePastExamStyle] = useState(true);
  const [timeLimitMinutes, setTimeLimitMinutes] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  useEffect(() => {
    if (examQuery.data && !title) {
      setTitle(`Simulado — ${examQuery.data.name}`);
    }
  }, [examQuery.data, title]);

  useEffect(() => {
    if (initializedTopics || flatTopics.length === 0) {
      return;
    }
    const rawPreselected = searchParams.get("topics");
    if (rawPreselected) {
      const coveredSet = new Set(coveredTopicIds);
      const requested = rawPreselected
        .split(",")
        .map((item) => item.trim())
        .filter((id) => coveredSet.has(id));
      setSelectedTopicIds(requested);
    }
    setInitializedTopics(true);
  }, [coveredTopicIds, flatTopics.length, initializedTopics, searchParams]);

  const mutation = useMutation({
    ...createSimulationMutation(),
    onSuccess: async (res) => {
      await queryClient.invalidateQueries({
        predicate: (query) => {
          const first = query.queryKey[0];
          return (
            typeof first === "object" &&
            first !== null &&
            "_id" in first &&
            ((first as { _id?: unknown })._id === "listSimulations" ||
              (first as { _id?: unknown })._id === "listJobs")
          );
        },
      });
      trackJob(res.job.id);
      void navigate(`/exams/${examId}`);
    },
  });

  const selectedSet = useMemo(() => new Set(selectedTopicIds), [selectedTopicIds]);

  const toggleTopic = (topicId: string) => {
    setSelectedTopicIds((prev) =>
      prev.includes(topicId) ? prev.filter((id) => id !== topicId) : [...prev, topicId],
    );
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setValidationError(null);

    if (title.trim().length < 2) {
      setValidationError("Informe um título com pelo menos 2 caracteres.");
      return;
    }
    if (selectedTopicIds.length === 0) {
      setValidationError("Selecione pelo menos um tópico da ementa com bibliografia ativa.");
      return;
    }
    const countNum = Number(questionCount);
    if (!Number.isInteger(countNum) || countNum < 1 || countNum > 50) {
      setValidationError("A quantidade de questões deve ser um inteiro entre 1 e 50.");
      return;
    }
    const timeNum = timeLimitMinutes.trim() ? Number(timeLimitMinutes.trim()) : null;
    if (timeNum !== null && (!Number.isInteger(timeNum) || timeNum < 1 || timeNum > 600)) {
      setValidationError("O tempo limite deve estar entre 1 e 600 minutos.");
      return;
    }

    mutation.mutate({
      path: { exam_id: examId },
      body: {
        title: title.trim(),
        topic_ids: selectedTopicIds,
        question_count: countNum,
        question_format: questionFormat ? questionFormat : null,
        difficulty,
        use_past_exam_style: usePastExamStyle,
        time_limit_minutes: timeNum,
      },
    });
  };

  const problem = mutation.error ? toApiProblemError(mutation.error) : null;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-slate-900">Configurar Simulado</h1>
        <p className="mt-1 text-sm text-slate-600">
          Selecione os tópicos cobertos pela sua bibliografia e dispare a geração agêntica com
          validação crítica e escólios verificáveis.
        </p>
      </div>

      {(validationError || problem) && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-900"
        >
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-red-600" />
          <div className="space-y-1">
            <p className="font-semibold">
              {validationError ?? formatApiErrorMessage(mutation.error)}
            </p>
            {problem?.errorCode === "insufficient_bibliography" && (
              <Link
                to={`/exams/${examId}/documents`}
                className="inline-block text-xs font-semibold underline"
              >
                Ir para o Acervo de Documentos enviar bibliografia
              </Link>
            )}
            {problem?.errorCode === "budget_exceeded" && (
              <Link to="/costs" className="inline-block text-xs font-semibold underline">
                Abrir Painel de Custos LLM
              </Link>
            )}
          </div>
        </div>
      )}

      <form onSubmit={handleSubmit} className="grid grid-cols-1 gap-6 lg:grid-cols-5" noValidate>
        {/* Left: Hierarchical Syllabus Topic Selector */}
        <Card className="lg:col-span-3">
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3">
            <div>
              <CardTitle>Tópicos da Ementa</CardTitle>
              <CardDescription>
                Apenas tópicos com chunks bibliográficos ativos podem ser selecionados (RF-09).
              </CardDescription>
            </div>
            {coveredTopicIds.length > 0 && (
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setSelectedTopicIds(coveredTopicIds)}
                >
                  Selecionar cobertos ({coveredTopicIds.length})
                </Button>
                {selectedTopicIds.length > 0 && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => setSelectedTopicIds([])}
                  >
                    Limpar
                  </Button>
                )}
              </div>
            )}
          </CardHeader>

          <CardContent>
            {syllabusQuery.isLoading ? (
              <p className="text-sm text-slate-500">Carregando árvore da ementa...</p>
            ) : tree.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-300 p-6 text-center text-sm text-slate-600">
                <BookOpen className="mx-auto h-6 w-6 text-slate-400" />
                <p className="mt-2 font-medium text-slate-900">Ementa vazia</p>
                <p className="mt-1 text-xs">
                  Cadastre os tópicos do edital e envie sua bibliografia antes de gerar simulados.
                </p>
                <Link
                  to={`/exams/${examId}/syllabus`}
                  className="mt-3 inline-block text-xs font-semibold text-slate-900 underline"
                >
                  Ir para a Ementa
                </Link>
              </div>
            ) : (
              <ul aria-label="Seletor de tópicos da ementa" className="space-y-1.5">
                {tree.map((rootNode) => (
                  <TopicSelectorNode
                    key={rootNode.id}
                    node={rootNode}
                    examId={examId}
                    selectedIds={selectedSet}
                    onToggle={toggleTopic}
                  />
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        {/* Right: Parameters & Launch */}
        <Card className="h-fit lg:col-span-2">
          <CardHeader>
            <CardTitle>Parâmetros do Simulado</CardTitle>
            <CardDescription>
              {selectedTopicIds.length} tópico(s) selecionado(s) para esta geração.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="sim-title">Título do simulado *</Label>
              <Input
                id="sim-title"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                placeholder="Ex.: Simulado Dir. Administrativo #1"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="sim-count">Questões (1–50) *</Label>
                <Input
                  id="sim-count"
                  type="number"
                  min={1}
                  max={50}
                  value={questionCount}
                  onChange={(event) => setQuestionCount(event.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="sim-time">Tempo (min, opcional)</Label>
                <Input
                  id="sim-time"
                  type="number"
                  min={1}
                  max={600}
                  placeholder="Livre"
                  value={timeLimitMinutes}
                  onChange={(event) => setTimeLimitMinutes(event.target.value)}
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="sim-format">Formato das questões</Label>
              <Select
                id="sim-format"
                value={questionFormat}
                onChange={(event) => setQuestionFormat(event.target.value as FormatChoice)}
              >
                <option value="">
                  Herdar padrão do exame (
                  {examQuery.data?.default_question_format === "true_false"
                    ? "Certo/Errado"
                    : "Múltipla escolha"}
                  )
                </option>
                <option value="multiple_choice">Múltipla escolha</option>
                <option value="true_false">Certo / Errado</option>
              </Select>
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="sim-difficulty">Nível de dificuldade</Label>
              <Select
                id="sim-difficulty"
                value={difficulty}
                onChange={(event) => setDifficulty(event.target.value as DifficultyChoice)}
              >
                <option value="mixed">Misto (balanceado)</option>
                <option value="easy">Fácil</option>
                <option value="medium">Médio</option>
                <option value="hard">Difícil</option>
              </Select>
            </div>

            <label className="flex items-start gap-2.5 rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs text-slate-700 cursor-pointer">
              <input
                type="checkbox"
                checked={usePastExamStyle}
                onChange={(event) => setUsePastExamStyle(event.target.checked)}
                className="mt-0.5 h-4 w-4 rounded border-slate-300 text-slate-900"
              />
              <span>
                <strong className="text-slate-900">Usar estilo de provas antigas (few-shot)</strong>
                <br />
                {examQuery.data?.coverage.active_past_question_count
                  ? `${examQuery.data.coverage.active_past_question_count} questão(ões) ativa(s) disponíveis no exame.`
                  : "Nenhuma prova antiga indexada ainda — os agentes usarão o padrão da banca."}
              </span>
            </label>

            <Button
              type="submit"
              className="w-full"
              disabled={mutation.isPending || coveredTopicIds.length === 0}
            >
              {mutation.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Sparkles className="h-4 w-4" />
              )}
              Gerar simulado fundamentado
            </Button>
          </CardContent>
        </Card>
      </form>
    </div>
  );
}
