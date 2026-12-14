import SyntaxHighlighter from 'react-syntax-highlighter/dist/esm/light-async';
import github from 'react-syntax-highlighter/dist/esm/styles/hljs/github';

const aliases = new Map([
  ['py', 'python'], ['sh', 'bash'], ['shell', 'bash'], ['js', 'javascript'],
  ['ts', 'typescript'], ['yml', 'yaml'], ['md', 'markdown'], ['rscript', 'r'],
]);

export default function HighlightedCode({ code, language }: { code: string; language: string }) {
  const id = (language || 'python').trim().toLowerCase();
  const grammar = aliases.get(id) || id;
  const supported = SyntaxHighlighter.supportedLanguages.includes(grammar);
  return <SyntaxHighlighter language={supported ? grammar : 'text'} style={github}
    customStyle={{ fontSize: 14, lineHeight: 1.55, padding: 16 }}>{code}</SyntaxHighlighter>;
}
