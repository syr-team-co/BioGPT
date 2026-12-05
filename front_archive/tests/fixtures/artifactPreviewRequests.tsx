import React, {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Button, Space} from 'antd';
import ArtifactPreviewDrawer from '../../src/pages/BioLab/components/ArtifactPreviewDrawer';
import {useArtifactsPanel} from '../../src/pages/BioLab/hooks/useArtifactsPanel';

function Fixture() {
  const [project, setProject] = useState('/mock/project');
  const panel = useArtifactsPanel({apiBaseUrl:'', currentFolder:project});
  const open = (name:string) => panel.handleOpenArtifactPreview({id:1, run_id:1, node_id:'test', path:`outputs/${name}.png`});
  return <main style={{padding:24, fontFamily:'Arial,sans-serif'}}>
    <h2>Preview request regression · synthetic images only</h2>
    <p>No BioGPT project files, credentials or model calls. Current test project: {project}</p>
    <Space wrap>
      <Button onClick={() => open('figure')}>Open test image</Button>
      <Button onClick={() => {open('slow'); setTimeout(() => open('latest'), 100);}}>Test rapid switch</Button>
      <Button onClick={() => open('flaky')}>Test retry</Button>
      <Button onClick={() => open('refresh')}>Test refresh failure</Button>
      <Button onClick={() => open('broken')}>Test image download failure</Button>
      <Button onClick={() => {open('slow'); setTimeout(panel.handleCloseArtifactPreview, 100);}}>Test close pending</Button>
      <Button onClick={() => {open('slow'); setTimeout(() => setProject('/mock/another-project'), 100);}}>Test project switch</Button>
    </Space>
    <ArtifactPreviewDrawer visible={panel.artifactPreviewVisible} artifact={panel.artifactPreviewItem}
      resolvedPath={panel.artifactPreviewResolvedPath} previewData={panel.artifactPreviewData}
      loading={panel.artifactPreviewLoading} error={panel.artifactPreviewError}
      onClose={panel.handleCloseArtifactPreview} onRefresh={panel.handleRefreshArtifactPreview} />
  </main>;
}
createRoot(document.getElementById('root')!).render(<Fixture />);
