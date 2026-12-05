import React, { CSSProperties, useEffect, useRef } from 'react';
// @ts-ignore
import SyntaxHighlighter from "react-syntax-highlighter";
// @ts-ignore
import { github as codeStyle } from "react-syntax-highlighter/dist/esm/styles/hljs";
import Clipboard from 'clipboard';
import { Button, CollapseProps, message, Popconfirm, theme, Collapse } from "antd";
import "./index.scss"
import classNames from "classnames";
import { CaretRightOutlined } from "@ant-design/icons";


interface ICodeBlockProps {
  language: string,
  code: string,
  codeStyle?: string
  headerText?: string,
  defaultExpand?: boolean
}

export default function CodeBlock(props: ICodeBlockProps) {

  const { token } = theme.useToken();

  const panelStyle: React.CSSProperties = {
    marginBottom: 24,
    background: token.colorFillAlter,
    borderRadius: token.borderRadiusLG,
    border: 'none',
  };

  const copyCode = () => {
    const clipboard = new Clipboard('.copy-button', {
      text: () => props?.code || "",
    });
    clipboard.on('success', (e) => {
      message.destroy()
      message.success("Code copied successfully")
      e.clearSelection();
    });
    clipboard.on('error', (e) => {
      message.destroy()
      message.error("Failed to copy code, please try again later" + e)
    });
  };

  const children = (
    <>
      <SyntaxHighlighter
        children={props?.code}
        language={props?.language || "python"}
        style={props?.codeStyle || {...codeStyle, fontSize: "0.12rem"}}
      />
      <Button
        type={"link"} size={"small"}
        className={classNames("copy-button", "copy-button-style")}
        onClick={copyCode}
        style={{color: "grey"}}
      >
        Copy Code
      </Button>
    </>
  )

  const getItems: (panelStyle: CSSProperties) => CollapseProps['items'] = (panelStyle) => [
    {
      key: '1',
      label: props?.headerText || props?.language || "View Code",
      children: children,
      style: panelStyle,
    }
  ];

  return (
    props?.code ?
      ( // @ts-ignore
        <div className={"code-block-container"}>
        <Collapse
          bordered={false}
          expandIcon={({ isActive }) => <CaretRightOutlined rotate={isActive ? 90 : 0} />}
          style={{ background: token.colorBgContainer }}
          items={getItems(panelStyle)}
          defaultActiveKey={props?.defaultExpand ? '1' : '0'}
        />
        </div>
        )
      :
      <></>
  );
}
