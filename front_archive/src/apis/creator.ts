import {
  ChatListVO,
  ChatMessageItem,
  ChatMessageListVO,
  ChatTabItem,
  CreateNewFolderDTO,
  CsvResultVO,
  DeleteFileFolderDTO,
  FileItem,
  FilePreviewVO,
  FileSystemVO,
  FileUploadDTO,
  PictureItem,
  PictureListVO, SetWorkDirDTO,
  UserInputDTO, WorkDirVO
} from "./type";

/**
 * createLoginVO
 */
export function createLoginVO(){
  return {
    phone: 123456
  }
}
// ChatTabItem 创建函数
export function createChatTabItem(id: number, name: string): ChatTabItem {
  return {
    id,
    name
  };
}

// ChatListVO 创建函数
export function createChatListVO(chatList: ChatTabItem[] = []): ChatListVO {
  return {
    chatList
  };
}

// ChatMessageItem 创建函数
export function createChatMessageItem(id: number, type: 'model' | 'user', content: string, language?: string, code?: string, codeRes?: string): ChatMessageItem {
  return {
    id,
    type,
    content,
    language,
    code,
    codeRes
  };
}

// ChatMessageListVO 创建函数
export function createChatMessageListVO(messages: ChatMessageItem[] = []): ChatMessageListVO {
  return {
    messages
  };
}

// UserInputDTO 创建函数
export function createUserInputDTO(chatId: number, userInput: string): UserInputDTO {
  return {
    chatId,
    userInput
  };
}

// PictureItem 创建函数
export function createPictureItem(id: number, path: string): PictureItem {
  return {
    id,
    path
  };
}

// PictureListVO 创建函数
export function createPictureListVO(pictureList: PictureItem[] = []): PictureListVO {
  return {
    pictureList
  };
}

// FileSystemVO 创建函数
export function createFileSystemVO(files: []): FileSystemVO {
  return {
    files: files
  };
}

// FileItem 创建函数
export function createFileItem(name: string, path: string, isFile: boolean, dirList: FileItem[] = []): FileItem {
  return {
    name,
    path,
    isFile,
    dirList
  };
}

// FilePreviewVO 创建函数
export function createFilePreviewVO(type: 'csv' | 'txt' | 'img' | '', csvResult: CsvResultVO, txtResult: string, imgResult: string, dataNotes: string = '', downloadUrl = ''): FilePreviewVO {
  return {
    type,
    csvResult,
    txtResult,
    imgResult, // url
    dataNotes,
    metaText: dataNotes,
    downloadUrl
  }
}

// 文件上传 DTO 创建器
export function createFileUploadDTO(file: any, path: string): FileUploadDTO {
  return {
    file,
    path
  };
}

// 新建文件夹 DTO 创建器
export function createCreateNewFolderDTO(newDirName: string, path: string): CreateNewFolderDTO {
  return {
    newDirName,
    path
  };
}

// 删除文件/文件夹 DTO 创建器
export function createDeleteFileFolderDTO(path: string, name: string): DeleteFileFolderDTO {
  return {
    path,
    name
  };
}

// 设置工作目录 DTO 创建器
export function createSetWorkDirDTO(path: string, name: string): SetWorkDirDTO {
  return {
    path,
    name
  };
}

// 获取工作目录 VO
export function createWorkDirVO(): WorkDirVO {
  return {
    workDir: '/examples/work/dir'
  }
}
