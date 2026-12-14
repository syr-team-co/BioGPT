import React, { memo, useState } from "react";
import apis from "../../../apis";
import { createDeleteFileFolderDTO } from "../../../apis/creator";
import { Button, Modal, Tooltip, type TreeDataNode } from "antd";
import { DeleteOutlined } from "@ant-design/icons";
import RenameEntryButton from './RenameEntryButton';

interface ITreeTitleProps {
  treeData: TreeDataNode;
  refreshFileList: () => Promise<void>;
}

const TreeTitle = (props: ITreeTitleProps) => {
  const { treeData, refreshFileList } = props;
  const [isModalOpen, setIsModalOpen] = useState(false);

  const nodePath = String(treeData?.key || "");
  const nodeTitle = String(treeData?.title || "");

  const handleOk = async () => {
    await apis.deleteFileFolder(createDeleteFileFolderDTO(nodePath, nodeTitle));
    setIsModalOpen(false);
    await refreshFileList();
  };

  const handleCancel = () => {
    setIsModalOpen(false);
  };

  return (
    <React.Fragment>
      <div className="file-tree-node">
        <span className="file-tree-node__name" title={nodeTitle}>
          {nodeTitle}
        </span>

        <span className="file-tree-node__actions" onClick={(e) => e.stopPropagation()}>
          <RenameEntryButton path={nodePath} name={nodeTitle} onChanged={refreshFileList} />
          <Tooltip title="Delete File">
            <Button
              className="file-tree-action-btn danger"
              icon={<DeleteOutlined />}
              type="text"
              size="small"
              onClick={() => setIsModalOpen(true)}
            />
          </Tooltip>
        </span>
      </div>

      <Modal title="Delete File" open={isModalOpen} onOk={handleOk} onCancel={handleCancel}>
        <p>Delete file {nodeTitle}?</p>
      </Modal>
    </React.Fragment>
  );
};

export default memo(TreeTitle);
