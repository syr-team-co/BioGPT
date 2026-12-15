import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  Connection,
  Controls,
  Edge,
  MiniMap,
  Node,
  Panel,
  ReactFlow,
  addEdge,
  useEdgesState,
  useNodesState,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  ApartmentOutlined,
  DeleteOutlined,
  FilePdfOutlined,
  ImportOutlined,
  LoadingOutlined,
  PlusOutlined,
  SaveOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import { Button, Card, Checkbox, Empty, Image, Input, Modal, Progress, Select, Space, Tag, Tooltip, Typography, Upload, message } from "antd";
import type { UploadProps } from "antd";

import apis from "../../apis";
import type { WorkflowPlan, WorkflowReference, WorkflowStep } from "../../apis/type";
import { readProjectWorkspaceFolder } from "../../utils/projectWorkspaceStorage";
import "./index.scss";

const { Text, Title } = Typography;

const NODE_STYLE: React.CSSProperties = {
  width: 230,
  padding: "12px 14px",
  border: "1px solid #cdd9ea",
  borderRadius: 12,
  background: "#fff",
  color: "#17243b",
  boxShadow: "0 8px 24px rgba(31, 65, 114, 0.08)",
  whiteSpace: "pre-wrap",
  textAlign: "left",
  fontSize: 13,
};

const INITIAL_NODES: Node[] = [
  {
    id: "workflow-start",
    position: { x: 220, y: 140 },
    data: { label: "Describe a scientific workflow or upload a paper to begin." },
    style: NODE_STYLE,
  },
];

const safeNodeId = (value: unknown, fallback: string): string => {
  const cleaned = String(value || fallback).trim().replace(/[^a-zA-Z0-9_.:-]/g, "_");
  return cleaned || fallback;
};

const buildPlanGraph = (steps: WorkflowStep[]): { nodes: Node[]; edges: Edge[] } => {
  const normalized = steps.map((step, index) => ({
    ...step,
    id: safeNodeId(step.id, `step_${index + 1}`),
    depends_on: Array.isArray(step.depends_on) ? step.depends_on.map(String) : [],
  }));
  const stepMap = new Map(normalized.map((step) => [step.id, step]));
  const depthMemo = new Map<string, number>();
  const getDepth = (id: string, visiting = new Set<string>()): number => {
    if (depthMemo.has(id)) return depthMemo.get(id) || 0;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const step = stepMap.get(id);
    const upstream = (step?.depends_on || []).filter((item) => stepMap.has(item));
    const depth = upstream.length ? Math.max(...upstream.map((item) => getDepth(item, new Set(visiting)))) + 1 : 0;
    depthMemo.set(id, depth);
    return depth;
  };
  const depthCounts = new Map<number, number>();
  const nodes = normalized.map((step, index) => {
    const depth = getDepth(step.id);
    const column = depthCounts.get(depth) || 0;
    depthCounts.set(depth, column + 1);
    const label = `${index + 1}. ${step.title || step.id}${step.description ? `\n${step.description}` : ""}`;
    return {
      id: step.id,
      position: { x: 90 + column * 290, y: 70 + depth * 165 },
      data: { label, workflowStep: step },
      style: NODE_STYLE,
    } satisfies Node;
  });
  const edges: Edge[] = [];
  normalized.forEach((step, index) => {
    const validUpstream = step.depends_on.filter((item) => stepMap.has(item) && item !== step.id);
    const upstream = validUpstream.length || index === 0 ? validUpstream : [normalized[index - 1].id];
    upstream.forEach((source) => {
      edges.push({
        id: `edge-${source}-${step.id}`,
        source,
        target: step.id,
        animated: true,
        style: { stroke: "#5b8def" },
      });
    });
  });
  return { nodes, edges };
};

const Workflow: React.FC = () => {
  const [nodes, setNodes, onNodesChange] = useNodesState(INITIAL_NODES);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [requestText, setRequestText] = useState("");
  const [generating, setGenerating] = useState(false);
  const [plan, setPlan] = useState<WorkflowPlan | null>(null);
  const [workerModel, setWorkerModel] = useState("");
  const [pdfPath, setPdfPath] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploadPercent, setUploadPercent] = useState(0);
  const [analyzing, setAnalyzing] = useState(false);
  const [logs, setLogs] = useState<string[]>([]);
  const [logOpen, setLogOpen] = useState(false);
  const [figures, setFigures] = useState<string[]>([]);
  const [savedReference, setSavedReference] = useState<WorkflowReference | null>(null);
  const [savingReference, setSavingReference] = useState(false);
  const [importingReference, setImportingReference] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [importFolder, setImportFolder] = useState(() => (
    readProjectWorkspaceFolder()
  ));
  const [importMode, setImportMode] = useState("method_reference");
  const [selectedStepIds, setSelectedStepIds] = useState<string[]>([]);
  const logEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    apis.getAppSettings().then((settings) => {
      setWorkerModel(String(settings.data?.model_routes?.worker?.model || ""));
    }).catch(() => undefined);
  }, []);

  useEffect(() => {
    if (logOpen) logEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [logs, logOpen]);

  const onConnect = useCallback((connection: Connection) => {
    setEdges((current) => addEdge({ ...connection, animated: true }, current));
  }, [setEdges]);

  const addNode = useCallback(() => {
    const label = window.prompt("New workflow step", "New analysis step");
    if (!label?.trim()) return;
    setNodes((current) => [
      ...current,
      {
        id: `manual-${Date.now()}`,
        position: { x: 160 + (current.length % 3) * 280, y: 100 + Math.floor(current.length / 3) * 160 },
        data: {
          label: label.trim(),
          workflowStep: { id: `manual-${Date.now()}`, title: label.trim(), depends_on: [] },
        },
        style: NODE_STYLE,
      },
    ]);
  }, [setNodes]);

  const clearCanvas = useCallback(() => {
    Modal.confirm({
      title: "Clear workflow canvas?",
      content: "The current draft and extracted figures will be removed from this scratch canvas.",
      okButtonProps: { danger: true },
      onOk: () => {
        setNodes([]);
        setEdges([]);
        setPlan(null);
        setSavedReference(null);
        setFigures([]);
      },
    });
  }, [setEdges, setNodes]);

  const generatePlan = useCallback(async () => {
    const prompt = requestText.trim();
    if (!prompt) {
      message.warning("Describe the workflow you want to create");
      return;
    }
    setGenerating(true);
    try {
      const response = await apis.generateWorkflowPlan({ userInput: prompt });
      const nextPlan = response.data;
      const graph = buildPlanGraph(nextPlan.steps || []);
      setPlan(nextPlan);
      setSavedReference(null);
      setNodes(graph.nodes);
      setEdges(graph.edges);
      setWorkerModel(nextPlan.model || workerModel);
      message.success("Editable workflow draft generated");
    } catch (error: any) {
      message.error(error?.data?.msg || error?.message || "Workflow generation failed");
    } finally {
      setGenerating(false);
    }
  }, [requestText, setEdges, setNodes, workerModel]);

  const canvasPlan = useMemo<WorkflowPlan | null>(() => {
    const workflowNodes = nodes.filter((node) => node.id !== "workflow-start");
    if (!workflowNodes.length) return null;
    const steps: WorkflowStep[] = workflowNodes.map((node, index) => {
      const stored = (node.data?.workflowStep || {}) as Partial<WorkflowStep>;
      const rawLabel = String(node.data?.label || stored.title || node.id);
      const [firstLine, ...rest] = rawLabel.split("\n");
      return {
        ...stored,
        id: node.id,
        title: String(stored.title || firstLine.replace(/^\d+\.\s*/, "") || node.id),
        description: String(stored.description || rest.join(" ")).trim(),
        depends_on: edges.filter((edge) => edge.target === node.id).map((edge) => edge.source),
      };
    });
    return {
      plan_name: plan?.plan_name || "Workflow reference",
      goal: plan?.goal || requestText.trim(),
      steps,
      model_route: plan?.model_route,
      model: plan?.model,
    };
  }, [edges, nodes, plan, requestText]);

  const saveReference = useCallback(async (): Promise<WorkflowReference | null> => {
    if (!canvasPlan) {
      message.warning("Create a workflow before saving it as a reference");
      return null;
    }
    setSavingReference(true);
    try {
      const response = await apis.saveWorkflowReference({
        plan: canvasPlan,
        workflow_id: savedReference?.workflow_id,
        source: { type: pdfPath ? "paper_workflow" : "workflow_canvas", path: pdfPath },
        source_figures: figures,
      });
      const reference = response.data;
      setSavedReference(reference);
      message.success(`Workflow reference saved · v${reference.version}`);
      return reference;
    } catch (error: any) {
      message.error(error?.data?.msg || error?.message || "Failed to save workflow reference");
      return null;
    } finally {
      setSavingReference(false);
    }
  }, [canvasPlan, figures, pdfPath, savedReference?.workflow_id]);

  const openImport = useCallback(async () => {
    const reference = await saveReference();
    if (!reference) return;
    setSelectedStepIds(reference.steps.map((step) => step.id));
    setImportFolder(readProjectWorkspaceFolder() || importFolder);
    setImportOpen(true);
  }, [importFolder, saveReference]);

  const importReference = useCallback(async () => {
    if (!savedReference || !importFolder.trim()) {
      message.warning("Choose a Research Workspace folder first");
      return;
    }
    if (!selectedStepIds.length) {
      message.warning("Select at least one workflow step");
      return;
    }
    setImportingReference(true);
    try {
      await apis.importWorkflowReference({
        folder: importFolder.trim(),
        workflow_id: savedReference.workflow_id,
        version: savedReference.version,
        selected_step_ids: selectedStepIds,
        import_mode: importMode,
      });
      setImportOpen(false);
      message.success("Workflow imported as a project reference");
    } catch (error: any) {
      message.error(error?.data?.msg || error?.message || "Failed to import workflow reference");
    } finally {
      setImportingReference(false);
    }
  }, [importFolder, importMode, savedReference, selectedStepIds]);

  const analyzePdf = useCallback(() => {
    if (!pdfPath.trim()) {
      message.warning("Upload a PDF or enter its path first");
      return;
    }
    setAnalyzing(true);
    setLogs([]);
    setFigures([]);
    setLogOpen(true);
    const source = new EventSource(`/api/workflow/pdf_analysis_stream?filePath=${encodeURIComponent(pdfPath.trim())}`);
    source.onmessage = (event) => {
      try {
        const item = JSON.parse(event.data || "{}");
        if (item.type === "log" || item.type === "progress" || item.type === "result_path") {
          setLogs((current) => [...current, String(item.data || "")]);
        } else if (item.type === "done") {
          const graphNodes = Array.isArray(item.data?.nodes)
            ? item.data.nodes.map((node: Node) => ({ ...node, style: { ...NODE_STYLE, ...(node.style || {}) } }))
            : [];
          setNodes(graphNodes);
          setEdges(Array.isArray(item.data?.edges) ? item.data.edges : []);
          setFigures(Array.isArray(item.images) ? item.images : []);
          setLogs((current) => [...current, "Workflow reconstruction complete."]);
          setAnalyzing(false);
          source.close();
          message.success("Paper workflow reconstructed");
        } else if (item.type === "error") {
          setLogs((current) => [...current, `ERROR: ${String(item.data || "Unknown error")}`]);
          setAnalyzing(false);
          source.close();
        }
      } catch {
        // Ignore malformed SSE chunks while keeping the stream alive.
      }
    };
    source.onerror = () => {
      setAnalyzing(false);
      source.close();
    };
  }, [pdfPath, setEdges, setNodes]);

  const uploadProps = useMemo<UploadProps>(() => ({
    accept: ".pdf,application/pdf",
    maxCount: 1,
    showUploadList: false,
    beforeUpload: (file) => {
      if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) {
        message.warning("Only PDF files are supported");
        return Upload.LIST_IGNORE;
      }
      return true;
    },
    customRequest: ({ file, onError, onSuccess }) => {
      setUploading(true);
      setUploadPercent(0);
      const form = new FormData();
      form.append("file", file as File);
      form.append("path", "./files");
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/files/upload", true);
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) setUploadPercent(Math.round((event.loaded / event.total) * 100));
      };
      xhr.onload = () => {
        setUploading(false);
        try {
          const payload = JSON.parse(xhr.responseText || "{}");
          const path = payload?.data?.path || payload?.data?.storage_path || "";
          if (xhr.status < 200 || xhr.status >= 300 || payload?.code !== 200 || !path) {
            throw new Error(payload?.msg || "PDF upload failed");
          }
          setPdfPath(String(path));
          setUploadPercent(100);
          message.success("PDF uploaded");
          onSuccess?.(payload);
        } catch (error: any) {
          onError?.(error);
          message.error(error?.message || "PDF upload failed");
        }
      };
      xhr.onerror = () => {
        setUploading(false);
        onError?.(new Error("PDF upload network error"));
      };
      xhr.send(form);
    },
  }), []);

  return (
    <div className="workflow-page">
      <Card className="workflow-command-card" styles={{ body: { padding: 16 } }}>
        <div className="workflow-heading">
          <div>
            <Space size={8}>
              <ApartmentOutlined className="workflow-heading-icon" />
              <Title level={4}>Workflow</Title>
              <Tag color="blue">editable draft canvas</Tag>
            </Space>
            <Text type="secondary">Sketch reusable automation here. Project execution remains governed by Research Workspace, Session, and Runtime.</Text>
          </div>
          <Tag color="geekblue">Specialist model · {workerModel || "loading"}</Tag>
        </div>

        <div className="workflow-input-row">
          <Input.TextArea
            data-bio-help="workflow.prompt"
            autoSize={{ minRows: 2, maxRows: 4 }}
            value={requestText}
            onChange={(event) => setRequestText(event.target.value)}
            onPressEnter={(event) => {
              if (!event.shiftKey) {
                event.preventDefault();
                void generatePlan();
              }
            }}
            placeholder="Describe a scientific workflow, for example: design a branched scRNA-seq analysis from raw matrices to validated findings"
          />
          <Button data-bio-help="workflow.generate" type="primary" loading={generating} onClick={() => void generatePlan()}>
            Generate workflow
          </Button>
        </div>

        <div className="workflow-pdf-row">
          <Input
            data-bio-help="workflow.upload"
            value={pdfPath}
            onChange={(event) => setPdfPath(event.target.value)}
            prefix={<FilePdfOutlined />}
            placeholder="Optional: upload a paper PDF to reconstruct its experimental workflow"
          />
          <Upload {...uploadProps}><Button data-bio-help="workflow.upload" icon={<UploadOutlined />} loading={uploading}>Upload PDF</Button></Upload>
          <Button data-bio-help="workflow.read" onClick={analyzePdf} loading={analyzing}>Read paper</Button>
        </div>
        {uploading ? <Progress percent={uploadPercent} size="small" /> : null}
        {plan ? <div className="workflow-plan-summary"><strong>{plan.plan_name}</strong><span>{plan.goal}</span></div> : null}
        {canvasPlan ? (
          <Space wrap className="workflow-reference-actions">
            <Button data-bio-help="workflow.save" icon={<SaveOutlined />} loading={savingReference} onClick={() => void saveReference()}>
              {savedReference ? `Save new version · v${savedReference.version}` : "Save as reference"}
            </Button>
            <Button data-bio-help="workflow.import" type="primary" icon={<ImportOutlined />} loading={savingReference} onClick={() => void openImport()}>
              Import into Research Workspace
            </Button>
            {savedReference ? <Tag color="cyan">{savedReference.workflow_id} · v{savedReference.version}</Tag> : null}
          </Space>
        ) : null}
      </Card>

      <div className="workflow-workspace">
        <div className="workflow-canvas">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            fitView
            deleteKeyCode={["Backspace", "Delete"]}
          >
            <Background color="#dce5f2" gap={22} />
            <Controls />
            <MiniMap pannable zoomable nodeColor="#dce9ff" />
            <Panel position="top-left" className="workflow-canvas-tools">
              <Tooltip title="Add a step manually"><Button icon={<PlusOutlined />} onClick={addNode}>Add node</Button></Tooltip>
              <Tooltip title="Clear this scratch canvas"><Button danger icon={<DeleteOutlined />} onClick={clearCanvas}>Clear</Button></Tooltip>
            </Panel>
          </ReactFlow>
        </div>

        <aside className="workflow-figures">
          <div className="workflow-figures-title">Source figures <Tag>{figures.length}</Tag></div>
          {figures.length ? figures.map((src, index) => (
            <Card key={`${src}-${index}`} size="small" cover={<Image src={src} alt={`Source figure ${index + 1}`} />}>
              <Text type="secondary">Figure {index + 1}</Text>
            </Card>
          )) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Figures extracted from a paper will appear here" />}
        </aside>
      </div>

      <Modal title="Workflow activity" open={logOpen} footer={null} onCancel={() => setLogOpen(false)} width={780}>
        <div className="workflow-log">
          {logs.map((item, index) => <div key={`${index}-${item}`}>{item}</div>)}
          {analyzing ? <div><LoadingOutlined /> Working…</div> : null}
          <div ref={logEndRef} />
        </div>
      </Modal>

      <Modal
        title="Import as project reference"
        open={importOpen}
        okText="Import reference"
        confirmLoading={importingReference}
        onOk={() => void importReference()}
        onCancel={() => setImportOpen(false)}
        width={720}
      >
        <Space direction="vertical" size={14} style={{ width: "100%" }}>
          <div>
            <Text strong>Research Workspace folder</Text>
            <Input value={importFolder} onChange={(event) => setImportFolder(event.target.value)} placeholder="/app/files/project" />
          </div>
          <div>
            <Text strong>Reference mode</Text>
            <Select
              data-bio-help="workflow.mode"
              value={importMode}
              onChange={setImportMode}
              style={{ width: "100%" }}
              options={[
                { value: "method_reference", label: "Method reference · adaptable (recommended)" },
                { value: "protocol_constraint", label: "Required protocol · deviations need explanation" },
                { value: "comparison", label: "Comparison only · do not adopt by default" },
              ]}
            />
          </div>
          <div>
            <Text strong>Selected workflow steps</Text>
            <Checkbox.Group
              value={selectedStepIds}
              onChange={(values) => setSelectedStepIds(values.map(String))}
              style={{ display: "grid", gap: 8, marginTop: 8 }}
              options={(savedReference?.steps || []).map((step) => ({ value: step.id, label: step.title }))}
            />
          </div>
          <Text type="secondary">Importing creates an immutable project reference. It does not create task cards or update scientific findings.</Text>
        </Space>
      </Modal>
    </div>
  );
};

export default Workflow;
