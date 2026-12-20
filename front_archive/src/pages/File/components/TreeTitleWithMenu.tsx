import { Button, Input, message, Modal, TreeDataNode } from "antd";
import React, { memo, useRef, useState } from "react";
import apis from "../../../apis";
import {
  createCreateNewFolderDTO,
  createDeleteFileFolderDTO,
  createFileUploadDTO,
} from "../../../apis/creator";
import {
  DeleteOutlined,
  FileAddOutlined,
  FolderAddOutlined,
  ReloadOutlined,
} from "@ant-design/icons";
import UploadFile from "../../../components/UploadFile";
import RenameEntryButton from './RenameEntryButton';

enum IconType {
  UPLOAD_FILE,
  NEW_FOLDER,
  DELETE,
}

const MODAL_TITLE: Record<IconType, string> = {
  [IconType.UPLOAD_FILE]: "Upload File to Current Directory",
  [IconType.NEW_FOLDER]: "Create New Folder",
  [IconType.DELETE]: "Delete Folder",
};

interface ITreeTitleWithMenuProps {
  treeData: TreeDataNode;
  refreshFileList: () => Promise<void> | void;
  refreshContents: () => Promise<void>;
  failed: boolean;
  protectRoot?: boolean;
  handleDropUpload?: (files: File[], targetPath: string) => Promise<void> | void;
}

interface IUploadFileMethods {
  emptyFileList: () => void;
}

const TreeTitleWithMenu = ({
  treeData,
  refreshFileList,
  refreshContents,
  failed,
  protectRoot,
  handleDropUpload,
}: ITreeTitleWithMenuProps) => {
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [inputValue, setInputValue] = useState("");
  const [editType, setEditType] = useState(IconType.UPLOAD_FILE);
  const [isDragOver, setIsDragOver] = useState(false);
  const uploadFileComponentRef = useRef<IUploadFileMethods>(null);
  const [fileList, setFileList] = useState<File[]>([]);

  const nodePath = String(treeData?.key || "");
  const nodeTitle = String(treeData?.title || "");

  const clearModalState = () => {
    setInputValue("");
    uploadFileComponentRef.current?.emptyFileList();
  };

  const getUploadFileList = (incomingFiles: unknown) => {
    setFileList(Array.isArray(incomingFiles) ? incomingFiles.filter((item): item is File => item instanceof File) : []);
  };

  const handleOk = async () => {
    switch (editType) {
      case IconType.UPLOAD_FILE:
        if (fileList.length === 0) {
          message.info("Please select files first.");
          return;
        }
        await Promise.all(fileList.map((file) => apis.uploadFile(createFileUploadDTO(file, nodePath))));
        break;
      case IconType.NEW_FOLDER: {
        const trimmed = inputValue.trim();
        if (!trimmed) {
          message.info("Please input a folder name.");
          return;
        }
        await apis.createNewFolder(createCreateNewFolderDTO(trimmed, nodePath));
        break;
      }
      case IconType.DELETE:
        await apis.deleteFileFolder(createDeleteFileFolderDTO(nodePath, nodeTitle));
        break;
      default:
        break;
    }

    setIsModalOpen(false);
    clearModalState();
    if (editType === IconType.DELETE) await refreshFileList();
    else await refreshContents();
  };

  const handleCancel = () => {
    setIsModalOpen(false);
    clearModalState();
  };

  const handlePressIcons = (iconType: IconType) => {
    setEditType(iconType);
    setIsModalOpen(true);
  };

  const isExternalFileDrag = (event: React.DragEvent<HTMLDivElement>) => {
    return Array.from(event.dataTransfer?.types || []).includes("Files");
  };

  const handleDragOver = (event: React.DragEvent<HTMLDivElement>) => {
    if (!handleDropUpload || !isExternalFileDrag(event)) return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "copy";
    setIsDragOver(true);
  };

  const handleDragLeave = (event: React.DragEvent<HTMLDivElement>) => {
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
      setIsDragOver(false);
    }
  };

  const handleDrop = async (event: React.DragEvent<HTMLDivElement>) => {
    if (!handleDropUpload || !isExternalFileDrag(event)) return;
    event.preventDefault();
    event.stopPropagation();
    setIsDragOver(false);

    const droppedFiles = Array.from(event.dataTransfer?.files || []).filter((item) => item instanceof File);
    if (droppedFiles.length === 0) {
      message.info("No files detected. Folder upload will be supported in a later step.");
      return;
    }

    await handleDropUpload(droppedFiles, nodePath);
  };

  return (
    <React.Fragment>
      <div
        className={`file-tree-node ${isDragOver ? "file-tree-node--drop-target" : ""}`}
        onDragEnter={handleDragOver}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        <span className="file-tree-node__name" title={nodeTitle}>
          {nodeTitle}
        </span>

        {failed && <Button data-bio-help="files.refreshFolder" size="small" type="link" danger onClick={e => {
          e.stopPropagation();
          void refreshContents();
        }}>Retry</Button>}
        <span className="file-tree-node__actions" title="" onClick={(e) => e.stopPropagation()}>
          <Button data-bio-help="files.refreshFolder" type="text" size="small" className="file-tree-action-btn" aria-label="Refresh folder"
            icon={<ReloadOutlined />} onClick={refreshContents} />
          {!protectRoot && <RenameEntryButton path={nodePath} name={nodeTitle} onChanged={refreshFileList} />}
          <Button
            data-bio-help="files.uploadHere" aria-label="Upload files to this folder"
            className="file-tree-action-btn"
            icon={<FileAddOutlined />}
            type="text"
            size="small"
            onClick={() => handlePressIcons(IconType.UPLOAD_FILE)}
          />
          <Button
            data-bio-help="files.newSubfolder" aria-label="Create subfolder"
            className="file-tree-action-btn"
            icon={<FolderAddOutlined />}
            type="text"
            size="small"
            onClick={() => handlePressIcons(IconType.NEW_FOLDER)}
          />
          {!protectRoot && <Button
            data-bio-help="files.deleteFolder" aria-label="Delete folder"
            className="file-tree-action-btn danger"
            icon={<DeleteOutlined />}
            type="text"
            size="small"
            onClick={() => handlePressIcons(IconType.DELETE)}
          />}
        </span>
      </div>

      <Modal title={MODAL_TITLE[editType]} open={isModalOpen} onOk={handleOk} onCancel={handleCancel}>
        <div>
          {editType === IconType.NEW_FOLDER && (
            <div>
              <div style={{ marginBottom: "8px" }}>Create folder in: {nodePath}</div>
              <Input
                data-bio-help="files.newSubfolder" aria-label="Subfolder name"
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value)}
                placeholder="Folder name"
              />
            </div>
          )}

          {editType === IconType.DELETE && (
            <p>Delete folder {nodeTitle}? All files under this folder will be removed.</p>
          )}


          {editType === IconType.UPLOAD_FILE && (
            <div>
              <div style={{ marginBottom: "8px" }}>Upload files to: {nodePath}</div>
              <UploadFile ref={uploadFileComponentRef} callback={getUploadFileList} />
            </div>
          )}
        </div>
      </Modal>
    </React.Fragment>
  );
};

export default memo(TreeTitleWithMenu);
