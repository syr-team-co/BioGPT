import React, { forwardRef, useImperativeHandle, useRef, useState } from 'react';
import { InboxOutlined } from '@ant-design/icons';
import type { UploadProps, UploadFile as UploadFileType } from 'antd';
import { message, Upload } from 'antd';

const { Dragger } = Upload;

const whiteList = [
  "text/plain",
  "text/csv",
  "image/jpeg",
  "image/png",
  "application/x-hdf",
  "application/x-h5ad",
  "application/octet-stream", // fallback MIME type for .h5 and .h5ad
  "application/vnd.ms-excel", // .xls
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", // .xlsx
];

interface IUploadFileProps {
  callback: Function;
}

export interface IUploadFileMethods {
  emptyFileList: () => void;
}

const UploadFile = forwardRef<IUploadFileMethods, IUploadFileProps>(({ callback }, ref) => {
  // 暴露子组件方法给父组件
  useImperativeHandle(ref, () => ({
    emptyFileList() {
      reff.current = [];
      setFileList([]);
      callback([]);
      console.log("===> Empty Success");
    },
  }));

  const [fileList, setFileList] = useState([]);
  const reff = useRef([]);

  const props: UploadProps = {
    multiple: true,

    onDrop(e) {
      console.log("Dropped files", e.dataTransfer.files);
    },

    customRequest: async (customOptions: any) => {
      console.log("===> CustomOptions", customOptions);
      const finalFileList = [...fileList, customOptions?.file];
      // @ts-ignore
      reff.current = [...reff.current, customOptions?.file];
      console.log("curFileList", reff.current);
      // @ts-ignore
      setFileList(reff.current);
      callback(reff.current);
    },

    fileList: fileList,

    onRemove: ({ uid }) => {
      // @ts-ignore
      const filteredFileList = fileList.filter(file => file?.uid !== uid);
      // @ts-ignore
      const refff = reff.current.filter(file => file?.uid !== uid);
      setFileList([...filteredFileList]);
      callback([...refff]);
    },

    beforeUpload: (file) => {
      console.log(file);
      return true;
    },
  };

  return (
    <Dragger {...props}>
      <p className="ant-upload-drag-icon">
        <InboxOutlined />
      </p>
      <p className="ant-upload-text">Click or drag files here to upload</p>
      <p className="ant-upload-hint">
        Please upload .txt / .csv / .png / .jpg / .h5 / .h5ad / .xls / .xlsx files only
      </p>
    </Dragger>
  );
});

export default UploadFile;