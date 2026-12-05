import React, { memo, useState } from "react";
import apis from "../../../apis";
import { createDeleteFileFolderDTO } from "../../../apis/creator";
import { Button, Modal, Tooltip } from "antd";
import { DeleteOutlined } from "@ant-design/icons";
import { setIsPrevDelete } from "../../../reducers/slices/commonSlice";
import { useAppDispatch } from "../../../hooks/useReduxState";
import RenameEntryButton from './RenameEntryButton';

interface ITreeTitleProps {
  treeData: any;
  id: any;
  refreshFileList: () => any;
}

const TreeTitle = (props: ITreeTitleProps) => {
  const { treeData, refreshFileList } = props;
  const [isModalOpen, setIsModalOpen] = useState(false);
  const dispatch = useAppDispatch();

  const nodePath = String(treeData?.key || "");
  const nodeTitle = String(treeData?.title || "");

  const handleOk = async () => {
    dispatch(setIsPrevDelete(true));
    await apis.deleteFileFolder(createDeleteFileFolderDTO(nodePath, nodeTitle));
    setIsModalOpen(false);
    if (refreshFileList) {
      refreshFileList();
    }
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
