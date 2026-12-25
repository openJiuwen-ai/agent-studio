/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.utils;

import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.FileWriter;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Enumeration;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;
import java.util.zip.ZipOutputStream;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.fail;

public class ZipValidationUtilsTest {

    /**
     * Unix 文件模式位：S_IFLNK（符号链接）、S_IFREG（普通文件）、S_IFDIR（目录），
     * 位于 ZIP 中央目录条目 external attributes 的高 16 位
     */
    private static final int UNIX_SYMLINK_MODE = 0120000;

    private static final int UNIX_REGULAR_FILE_MODE = 0100000;

    private static final int UNIX_DIRECTORY_MODE = 040000;

    /**
     * ZIP 中央目录结构常量（PKWARE APPNOTE），用于在测试中直接改写条目的 external attributes
     */
    private static final long END_OF_CENTRAL_DIR_SIGNATURE = 0x06054b50L;

    private static final long ZIP64_END_OF_CENTRAL_DIR_SIGNATURE = 0x06064b50L;

    private static final long ZIP64_END_OF_CENTRAL_DIR_LOCATOR_SIGNATURE = 0x07064b50L;

    private static final int END_OF_CENTRAL_DIR_MIN_LENGTH = 22;

    private static final int ZIP64_END_OF_CENTRAL_DIR_FIXED_LENGTH = 56;

    private static final int ZIP64_END_OF_CENTRAL_DIR_LOCATOR_LENGTH = 20;

    private static final int CENTRAL_DIR_HEADER_FIXED_LENGTH = 46;

    private static final int CEN_OFFSET_EXTERNAL_ATTRIBUTES = 38;

    @TempDir
    Path tempDir;

    private File validZipFile;
    private File emptyFile;
    private File nonZipFile;
    private File oversizedFile;
    private File nestedZipFile;
    private File pathTraversalFile;
    private File symlinkFile;
    private File deepPathFile;
    private File unsafeFile;

    @BeforeEach
    public void setUp() throws IOException {
        // 创建有效的ZIP文件
        validZipFile = createValidZipFile();

        // 创建空文件
        emptyFile = tempDir.resolve("empty.zip").toFile();
        emptyFile.createNewFile();

        // 创建非ZIP文件
        nonZipFile = tempDir.resolve("nonzip.txt").toFile();
        try (FileWriter writer = new FileWriter(nonZipFile)) {
            writer.write("This is not a ZIP file");
        }

        // 创建大文件（超过10MB）
        oversizedFile = tempDir.resolve("oversized.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(oversizedFile);
             BufferedOutputStream bos = new BufferedOutputStream(fos)) {
            byte[] largeData = new byte[11 * 1024 * 1024]; // 11MB
            bos.write(largeData);
        }

        // 创建嵌套ZIP文件
        nestedZipFile = createNestedZipFile();

        // 创建路径穿越文件
        pathTraversalFile = createPathTraversalFile();

        // 创建含真实 Unix 符号链接条目的 ZIP
        symlinkFile = createSymlinkFile();

        // 创建深路径文件
        deepPathFile = createDeepPathFile();

        // 创建不安全文件
        unsafeFile = createUnsafeFile();
    }

    // 创建有效的ZIP文件
    private File createValidZipFile() throws IOException {
        File zipFile = tempDir.resolve("valid.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zipFile);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            // 添加SKILL.md文件，放在valid目录下
            ZipEntry skillMdEntry = new ZipEntry("valid/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            String skillMdContent = """
                    ---
                    name: valid
                    description: A valid skill
                    license: MIT
                    allowed-tools: []
                    metadata: {}
                    compatibility: "version1"
                    ---
                    # Skill Description
                    This is a valid skill description.""";
            zos.write(skillMdContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            // 添加其他文件
            ZipEntry otherFileEntry = new ZipEntry("README.md");
            zos.putNextEntry(otherFileEntry);
            String otherContent = "# Readme\nThis is readme content.";
            zos.write(otherContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        return zipFile;
    }

    // 创建嵌套ZIP文件
    private File createNestedZipFile() throws IOException {
        File nestedZip = tempDir.resolve("nested.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(nestedZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry outerEntry = new ZipEntry("skill-creator.zip");
            zos.putNextEntry(outerEntry);
            String zipContent = "PK0304" + Arrays.toString("This is a nested ZIP file".getBytes(StandardCharsets.UTF_8));
            zos.write(zipContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        return nestedZip;
    }

    // 创建路径穿越文件
    private File createPathTraversalFile() throws IOException {
        File traversalFile = tempDir.resolve("traversal.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(traversalFile);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry entry1 = new ZipEntry("normal/file.txt");
            zos.putNextEntry(entry1);
            zos.write("normal content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry entry2 = new ZipEntry("../important/confidential.txt");
            zos.putNextEntry(entry2);
            zos.write("secret content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        return traversalFile;
    }

    /**
     * 为 zip 中指定条目把 Unix 模式写入 external attributes 高 16 位。
     *
     * <p>JDK 的 {@link ZipOutputStream} / {@link ZipEntry} 不支持设置 external attributes，
     * 因此在 zip 写完后直接改写中央目录中该条目的 4 字节 external attributes
     * （PKWARE APPNOTE：Central Directory File Header 偏移 38），等价于 Unix 平台打包工具写入的条目属性。</p>
     */
    private static void setEntryUnixMode(File zipFile, String entryName, int mode) throws IOException {
        byte[] bytes = Files.readAllBytes(zipFile.toPath());
        ByteBuffer buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);

        // 与生产代码一致：只认恰好结束于文件末尾的 EOCD（归档注释里可能嵌有伪造记录）
        int endOfCentralDir = findEndOfCentralDirectory(bytes);
        assertTrue(endOfCentralDir >= 0, "End of central directory record not found");

        int entryCount = Short.toUnsignedInt(buffer.getShort(endOfCentralDir + 10));
        int pos = buffer.getInt(endOfCentralDir + 16);
        for (int i = 0; i < entryCount; i++) {
            int nameLength = Short.toUnsignedInt(buffer.getShort(pos + 28));
            int extraLength = Short.toUnsignedInt(buffer.getShort(pos + 30));
            int commentLength = Short.toUnsignedInt(buffer.getShort(pos + 32));
            String name = new String(bytes, pos + CENTRAL_DIR_HEADER_FIXED_LENGTH, nameLength, StandardCharsets.UTF_8);
            if (name.equals(entryName)) {
                buffer.putInt(pos + CEN_OFFSET_EXTERNAL_ATTRIBUTES, mode << 16);
                Files.write(zipFile.toPath(), bytes);
                return;
            }
            pos += CENTRAL_DIR_HEADER_FIXED_LENGTH + nameLength + extraLength + commentLength;
        }
        fail("Entry not found in zip: " + entryName);
    }

    /**
     * 文件中位置最大（反向扫描最先命中）的 EOCD 签名偏移，不校验其注释长度；不存在返回 -1
     */
    private static int firstEocdSignatureOnBackwardScan(byte[] bytes) {
        ByteBuffer buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);
        for (int pos = bytes.length - END_OF_CENTRAL_DIR_MIN_LENGTH; pos >= 0; pos--) {
            if (Integer.toUnsignedLong(buffer.getInt(pos)) == END_OF_CENTRAL_DIR_SIGNATURE) {
                return pos;
            }
        }
        return -1;
    }

    /**
     * 与生产代码 findEndOfCentralDirectory 相同的规则：取恰好结束于文件末尾（pos + 22 + commentLength == 文件长度）的 EOCD；不存在返回 -1
     */
    private static int findEndOfCentralDirectory(byte[] bytes) {
        ByteBuffer buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);
        for (int pos = bytes.length - END_OF_CENTRAL_DIR_MIN_LENGTH; pos >= 0; pos--) {
            if (Integer.toUnsignedLong(buffer.getInt(pos)) == END_OF_CENTRAL_DIR_SIGNATURE) {
                int commentLength = Short.toUnsignedInt(buffer.getShort(pos + 20));
                if (pos + END_OF_CENTRAL_DIR_MIN_LENGTH + commentLength == bytes.length) {
                    return pos;
                }
            }
        }
        return -1;
    }

    /**
     * 构造一条伪造的 EOCD 记录（22 字节，commentLength 为 0），可直接作为 ZipOutputStream.setComment 的归档注释：
     * 每个字节都以同值的 char（均 <= 0x7F）表示，UTF-8 编码后与原字节一一对应。
     * 伪造记录本身并不结束于文件末尾，其 commentLength 只是用来骗过"反向扫描取第一个签名"的 EOCD 定位逻辑。
     */
    private static String forgedEndOfCentralDirectory(int entryCount, int centralDirSize, int centralDirOffset) {
        ByteBuffer record = ByteBuffer.allocate(END_OF_CENTRAL_DIR_MIN_LENGTH).order(ByteOrder.LITTLE_ENDIAN);
        record.putInt((int) END_OF_CENTRAL_DIR_SIGNATURE);
        record.putShort((short) 0);           // number of this disk
        record.putShort((short) 0);           // disk where central directory starts
        record.putShort((short) entryCount);  // entries on this disk
        record.putShort((short) entryCount);  // total entries
        record.putInt(centralDirSize);        // size of central directory
        record.putInt(centralDirOffset);      // offset of central directory
        record.putShort((short) 0);           // ZIP comment length
        StringBuilder comment = new StringBuilder();
        for (byte b : record.array()) {
            comment.append((char) (b & 0xFF));
        }
        return comment.toString();
    }

    /**
     * 拼接多段字节（用于构造"zip 前带附加数据"的文件）
     */
    private static byte[] concat(byte[]... parts) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] part : parts) {
            out.write(part);
        }
        return out.toByteArray();
    }

    /**
     * 把常规 zip 改写成 ZIP64：在中央目录和经典 EOCD 之间插入 56 字节 Zip64 EOCD + 20 字节 locator，
     * 并把经典 EOCD 的条目数 / 中央目录大小 / 偏移改成 0xFFFF / 0xFFFFFFFF 占位。归档注释保持不变。
     */
    private static byte[] rewriteAsZip64(byte[] zip) throws IOException {
        int eocd = findEndOfCentralDirectory(zip);
        assertTrue(eocd >= 0, "End of central directory record not found");
        ByteBuffer src = ByteBuffer.wrap(zip).order(ByteOrder.LITTLE_ENDIAN);
        int entryCount = Short.toUnsignedInt(src.getShort(eocd + 10));
        long centralDirSize = Integer.toUnsignedLong(src.getInt(eocd + 12));
        long centralDirOffset = Integer.toUnsignedLong(src.getInt(eocd + 16));
        int commentLength = Short.toUnsignedInt(src.getShort(eocd + 20));

        ByteBuffer zip64Eocd = ByteBuffer.allocate(ZIP64_END_OF_CENTRAL_DIR_FIXED_LENGTH)
                .order(ByteOrder.LITTLE_ENDIAN);
        zip64Eocd.putInt((int) ZIP64_END_OF_CENTRAL_DIR_SIGNATURE);
        zip64Eocd.putLong(ZIP64_END_OF_CENTRAL_DIR_FIXED_LENGTH - 12);
        zip64Eocd.putShort((short) 45);
        zip64Eocd.putShort((short) 45);
        zip64Eocd.putInt(0);
        zip64Eocd.putInt(0);
        zip64Eocd.putLong(entryCount);
        zip64Eocd.putLong(entryCount);
        zip64Eocd.putLong(centralDirSize);
        zip64Eocd.putLong(centralDirOffset);

        ByteBuffer locator = ByteBuffer.allocate(ZIP64_END_OF_CENTRAL_DIR_LOCATOR_LENGTH)
                .order(ByteOrder.LITTLE_ENDIAN);
        locator.putInt((int) ZIP64_END_OF_CENTRAL_DIR_LOCATOR_SIGNATURE);
        locator.putInt(0);
        locator.putLong(eocd);
        locator.putInt(1);

        ByteBuffer classic = ByteBuffer.allocate(END_OF_CENTRAL_DIR_MIN_LENGTH).order(ByteOrder.LITTLE_ENDIAN);
        classic.putInt((int) END_OF_CENTRAL_DIR_SIGNATURE);
        classic.putShort((short) 0xFFFF);
        classic.putShort((short) 0xFFFF);
        classic.putShort((short) 0xFFFF);
        classic.putShort((short) 0xFFFF);
        classic.putInt(0xFFFFFFFF);
        classic.putInt(0xFFFFFFFF);
        classic.putShort((short) commentLength);

        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(zip, 0, eocd);
        out.write(zip64Eocd.array());
        out.write(locator.array());
        out.write(classic.array());
        out.write(zip, eocd + END_OF_CENTRAL_DIR_MIN_LENGTH, commentLength);
        return out.toByteArray();
    }

    /**
     * 断言样本已进入 ZIP64 路径：经典 EOCD 使用占位值，且其前方是 Zip64 EOCD。
     */
    private static void assertZip64Layout(byte[] zip) {
        int eocd = findEndOfCentralDirectory(zip);
        assertTrue(eocd >= 0, "End of central directory record not found");
        ByteBuffer buffer = ByteBuffer.wrap(zip).order(ByteOrder.LITTLE_ENDIAN);
        int entryCount = Short.toUnsignedInt(buffer.getShort(eocd + 10));
        long centralDirSize = Integer.toUnsignedLong(buffer.getInt(eocd + 12));
        long centralDirOffset = Integer.toUnsignedLong(buffer.getInt(eocd + 16));
        assertTrue(entryCount == 0xFFFF || centralDirSize == 0xFFFFFFFFL || centralDirOffset == 0xFFFFFFFFL,
                "classic EOCD should use ZIP64 placeholders");
        int zip64End = eocd - ZIP64_END_OF_CENTRAL_DIR_LOCATOR_LENGTH - ZIP64_END_OF_CENTRAL_DIR_FIXED_LENGTH;
        assertTrue(zip64End >= 0, "Zip64 EOCD should precede classic EOCD");
        assertEquals(ZIP64_END_OF_CENTRAL_DIR_SIGNATURE, Integer.toUnsignedLong(buffer.getInt(zip64End)));
    }

    // 创建含真实 Unix 符号链接条目的 ZIP（条目内容为链接目标路径，external attributes 高 16 位为 S_IFLNK）
    private File createSymlinkFile() throws IOException {
        File symlinkZip = tempDir.resolve("symlink.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(symlinkZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry entry1 = new ZipEntry("normal/file.txt");
            zos.putNextEntry(entry1);
            zos.write("normal content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry entry2 = new ZipEntry("normal/shortcut.lnk");
            zos.putNextEntry(entry2);
            zos.write("../../../etc/passwd".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        setEntryUnixMode(symlinkZip, "normal/file.txt", UNIX_REGULAR_FILE_MODE | 0644);
        setEntryUnixMode(symlinkZip, "normal/shortcut.lnk", UNIX_SYMLINK_MODE | 0777);
        return symlinkZip;
    }

    // 创建深路径文件
    private File createDeepPathFile() throws IOException {
        File deepZip = tempDir.resolve("deep.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(deepZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            // 创建超过10层深的路径
            String deepPath = "level1/level2/level3/level4/level5/level6/level7/level8/level9/level10/level11/file.txt";
            ZipEntry entry = new ZipEntry(deepPath);
            zos.putNextEntry(entry);
            zos.write("deep content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        return deepZip;
    }

    // 创建不安全文件
    private File createUnsafeFile() throws IOException {
        File unsafeZip = tempDir.resolve("unsafe.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(unsafeZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            // 添加无效的SKILL.md文件
            ZipEntry skillMdEntry = new ZipEntry("unsafe/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            String invalidSkillMdContent = "---\nname: <script>alert('xss')</script>\ndescription: Invalid skill\n---";
            zos.write(invalidSkillMdContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        return unsafeZip;
    }

    // ==================== validateZipFile 方法测试用例 ====================

    /**
     * 测试有效ZIP文件
     */
    @Test
    public void testValidateZipFile_ValidZip() {
        // 创建包含有效SKILL.md的ZIP文件
        File validZip = tempDir.resolve("test-skill.zip").toFile();
        try {
            try (FileOutputStream fos = new FileOutputStream(validZip);
                 ZipOutputStream zos = new ZipOutputStream(fos)) {

                // 创建子目录，并在其中放置SKILL.md文件
                ZipEntry skillMdEntry = new ZipEntry("test-skill/SKILL.md");
                zos.putNextEntry(skillMdEntry);
                String skillMdContent = "---\nname: test-skill\ndescription: Test skill\nlicense: MIT\nallowed-tools: []\nmetadata: {}\ncompatibility: \"version1\"\n---\n# Test Description";
                zos.write(skillMdContent.getBytes(StandardCharsets.UTF_8));
                zos.closeEntry();
            }

            // 验证有效ZIP文件不会抛出异常
            assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(validZip));
        } catch (IOException e) {
            fail("创建测试文件失败: " + e.getMessage());
        }
    }

    /**
     * 测试空文件
     */
    @Test
    public void testValidateZipFile_EmptyFile() {
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(emptyFile);
        });
        assertEquals(StudioError.ILLEGAL_FILE_TYPE, exception.getErrorCode());
    }

    /**
     * 测试不存在文件
     */
    @Test
    public void testValidateZipFile_NonExistentFile() {
        File nonExistentFile = tempDir.resolve("nonexistent.zip").toFile();
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(nonExistentFile);
        });
        assertEquals(StudioError.ILLEGAL_FILE, exception.getErrorCode());
    }

    /**
     * 测试非ZIP文件
     */
    @Test
    public void testValidateZipFile_NonZipFile() {
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(nonZipFile);
        });
        assertEquals(StudioError.ILLEGAL_FILE_TYPE, exception.getErrorCode());
    }

    /**
     * 测试文件大小超过限制
     */
    @Test
    public void testValidateZipFile_OversizedFile() {
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(oversizedFile);
        });
        assertEquals(StudioError.ILLEGAL_FILE_TYPE, exception.getErrorCode());
    }

    /**
     * 测试嵌套ZIP文件
     */
    @Test
    public void testValidateZipFile_NestedZip() {
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(nestedZipFile);
        });
        assertEquals(StudioError.FILE_NESTED_ZIP, exception.getErrorCode());
    }

    /**
     * 测试路径穿越
     */
    @Test
    public void testValidateZipFile_PathTraversal() {
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(pathTraversalFile);
        });
        assertEquals(StudioError.INSECURE_PATH, exception.getErrorCode());
    }

    /**
     * 负向：zip 条目名以 "/" 开头（绝对路径）→ 拦截，避免 destDir.resolve 写出临时目录外。
     * 覆盖意见 C：validateZipSecurity 原仅拦截 ".." 相对穿越，未拦截绝对路径条目。
     */
    @Test
    public void testValidateZipFile_AbsolutePathEntry() throws IOException {
        File absZip = tempDir.resolve("absolute-entry.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(absZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry absEntry = new ZipEntry("/etc/passwd");
            zos.putNextEntry(absEntry);
            zos.write("evil".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(absZip));
        assertEquals(StudioError.INSECURE_PATH, exception.getErrorCode());
    }

    /**
     * 负向：zip 条目名为 Windows 盘符绝对路径（如 C:\evil.txt）→ 拦截。
     * 覆盖意见 C：Windows 盘符路径穿越。
     */
    @Test
    public void testValidateZipFile_WindowsDriveAbsolutePathEntry() throws IOException {
        File driveZip = tempDir.resolve("drive-entry.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(driveZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry driveEntry = new ZipEntry("C:\\evil.txt");
            zos.putNextEntry(driveEntry);
            zos.write("evil".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(driveZip));
        assertEquals(StudioError.INSECURE_PATH, exception.getErrorCode());
    }

    /**
     * 测试符号链接：条目 external attributes 高 16 位带 S_IFLNK → 拒绝（与文件名无关）
     */
    @Test
    public void testValidateZipFile_Symlink() {
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(symlinkFile);
        });
        assertEquals(StudioError.UNSAFE_PATH, exception.getErrorCode());
    }

    /**
     * 负向：仅文件类型位为 S_IFLNK（不带权限位）的条目同样识别为符号链接
     */
    @Test
    public void testValidateZipFile_SymlinkWithoutPermissionBits() throws IOException {
        File zip = tempDir.resolve("symlink-bare-mode.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: link\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        setEntryUnixMode(zip, "my-skill/SKILL.md", UNIX_SYMLINK_MODE);

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(zip));
        assertEquals(StudioError.UNSAFE_PATH, exception.getErrorCode());
    }

    /**
     * 负向：包内同时含合法 SKILL.md 与真实符号链接条目 → 仍按 UNSAFE_PATH 拒绝
     */
    @Test
    public void testValidateZipFile_SymlinkInsideValidSkillPackage() throws IOException {
        File zip = tempDir.resolve("symlink-valid-skill.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: has symlink\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            zos.putNextEntry(new ZipEntry("my-skill/evil-link"));
            zos.write("/etc/passwd".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        setEntryUnixMode(zip, "my-skill/evil-link", UNIX_SYMLINK_MODE | 0777);

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(zip));
        assertEquals(StudioError.UNSAFE_PATH, exception.getErrorCode());
    }

    /**
     * 带归档注释的 zip：中央目录定位不受 EOCD 注释影响，无符号链接时正常导入，含符号链接条目（即使排在首位）仍被拒绝
     */
    @Test
    public void testValidateZipFile_ZipWithArchiveComment() throws IOException {
        File validZip = tempDir.resolve("comment-valid.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(validZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.setComment("archive comment");
            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: commented\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(validZip));
        assertEquals("my-skill", frontmatter.get("name"));

        File symlinkZip = tempDir.resolve("comment-symlink.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(symlinkZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.setComment("archive comment");
            zos.putNextEntry(new ZipEntry("my-skill/link"));
            zos.write("/etc/passwd".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: commented\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        setEntryUnixMode(symlinkZip, "my-skill/link", UNIX_SYMLINK_MODE | 0777);

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(symlinkZip));
        assertEquals(StudioError.UNSAFE_PATH, exception.getErrorCode());
    }

    /**
     * 负向：真实 EOCD 的归档注释里嵌入伪造的 EOCD（PK\x05\x06 签名 + 较小的 commentLength = 0，条目数 0），
     * 且伪造记录是文件中最后一个签名：反向扫描会先命中它，并按其指向的（攻击者控制的）中央目录解析，
     * 从而漏掉真实符号链接条目（JDK ZipFile 仍按真实 EOCD 解压，符号链接条目会随包入库）。
     * 合法 EOCD 必须恰好结束于文件末尾，伪造记录不满足该条件被跳过 → 真实符号链接仍被拦截。
     */
    @Test
    public void testValidateZipFile_ForgedEocdInArchiveComment_SymlinkStillRejected() throws IOException {
        File zip = tempDir.resolve("forged-eocd-symlink.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: forged eocd\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            zos.putNextEntry(new ZipEntry("my-skill/evil-link"));
            zos.write("/etc/passwd".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            // 注释 = 伪造 EOCD（commentLength = 0）+ 填充字节：伪造记录本身并不结束于文件末尾
            zos.setComment(forgedEndOfCentralDirectory(0, 0, 0) + "forged-eocd-padding");
        }
        setEntryUnixMode(zip, "my-skill/evil-link", UNIX_SYMLINK_MODE | 0777);

        // 攻击几何：反向扫描最先命中的签名是伪造记录（位于真实 EOCD 之后），且它不结束于文件末尾
        byte[] bytes = Files.readAllBytes(zip.toPath());
        int forgedPos = firstEocdSignatureOnBackwardScan(bytes);
        int realPos = findEndOfCentralDirectory(bytes);
        assertTrue(forgedPos > realPos, "forged EOCD should be hit first by a backward scan");
        assertTrue(forgedPos + END_OF_CENTRAL_DIR_MIN_LENGTH < bytes.length, "forged EOCD must not end at EOF");

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(zip));
        assertEquals(StudioError.UNSAFE_PATH, exception.getErrorCode());
    }

    /**
     * 正向：同样的伪造 EOCD 注释但包内无符号链接 → 仍按真实 EOCD 定位中央目录，正常导入（不因修复误拒）
     */
    @Test
    public void testValidateZipFile_ForgedEocdInArchiveComment_NoSymlinkStillImports() throws IOException {
        File zip = tempDir.resolve("forged-eocd-valid.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: forged eocd but harmless\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
            zos.setComment(forgedEndOfCentralDirectory(0, 0, 0) + "forged-eocd-padding");
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("my-skill", frontmatter.get("name"));
        assertEquals("forged eocd but harmless", frontmatter.get("description"));
    }

    /**
     * 回归：zip 前带附加数据（如自解压头，文件首 4 字节仍是 PK\x03\x04）时，EOCD 记录的中央目录偏移与实际位置不符，
     * validateNoSymbolicLink 按 EOCD 位置回退定位真实中央目录：含符号链接 → 拒绝；不含 → 正常导入。
     * EOCD 改为"必须恰好结束于文件末尾"后，该回退逻辑保持不变。
     */
    @Test
    public void testValidateZipFile_PrependedDataBeforeZip() throws IOException {
        File stub = tempDir.resolve("stub.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(stub);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.putNextEntry(new ZipEntry("stub/readme.txt"));
            zos.write("prepended data".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        byte[] stubBytes = Files.readAllBytes(stub.toPath());

        File symlinkZip = tempDir.resolve("prepended-symlink.zip").toFile();
        Files.write(symlinkZip.toPath(), concat(stubBytes, Files.readAllBytes(symlinkFile.toPath())));
        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(symlinkZip));
        assertEquals(StudioError.UNSAFE_PATH, exception.getErrorCode());

        File validZip = tempDir.resolve("prepended-valid.zip").toFile();
        Files.write(validZip.toPath(), concat(stubBytes, Files.readAllBytes(validZipFile.toPath())));
        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(validZip));
        assertEquals("valid", frontmatter.get("name"));
    }

    /**
     * 正向：合法 ZIP64 skill 包（中央目录之后还有 Zip64 EOCD + locator 才到经典 EOCD）应能导入，
     * 不能按经典 EOCD 回退把 pos 落到 Zip64 EOCD 上误拒为 ILLEGAL_FILE。
     */
    @Test
    public void testValidateZipFile_Zip64ValidSkillImports() throws IOException {
        File zip = tempDir.resolve("zip64-valid.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: zip64 skill\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        byte[] zip64 = rewriteAsZip64(Files.readAllBytes(zip.toPath()));
        assertZip64Layout(zip64);
        Files.write(zip.toPath(), zip64);

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("my-skill", frontmatter.get("name"));
        assertEquals("zip64 skill", frontmatter.get("description"));
    }

    /**
     * 负向：ZIP64 包的归档注释里嵌入伪造 EOCD，且含真实符号链接。
     * 合法 EOCD 仍须恰好结束于文件末尾，伪造记录被跳过，按 Zip64 EOCD 定位中央目录后拦截符号链接。
     */
    @Test
    public void testValidateZipFile_Zip64ForgedEocdInArchiveComment_SymlinkStillRejected() throws IOException {
        File zip = tempDir.resolve("zip64-forged-eocd-symlink.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: zip64 forged eocd\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            zos.putNextEntry(new ZipEntry("my-skill/evil-link"));
            zos.write("/etc/passwd".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            zos.setComment(forgedEndOfCentralDirectory(0, 0, 0) + "forged-eocd-padding");
        }
        setEntryUnixMode(zip, "my-skill/evil-link", UNIX_SYMLINK_MODE | 0777);
        byte[] zip64 = rewriteAsZip64(Files.readAllBytes(zip.toPath()));
        assertZip64Layout(zip64);
        Files.write(zip.toPath(), zip64);

        byte[] bytes = Files.readAllBytes(zip.toPath());
        int forgedPos = firstEocdSignatureOnBackwardScan(bytes);
        int realPos = findEndOfCentralDirectory(bytes);
        assertTrue(forgedPos > realPos, "forged EOCD should be hit first by a backward scan");
        assertTrue(forgedPos + END_OF_CENTRAL_DIR_MIN_LENGTH < bytes.length, "forged EOCD must not end at EOF");

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(zip));
        assertEquals(StudioError.UNSAFE_PATH, exception.getErrorCode());
    }

    /**
     * 正向：同样的 ZIP64 + 伪造 EOCD 注释但包内无符号链接 → 仍按真实 Zip64 EOCD 定位中央目录，正常导入。
     */
    @Test
    public void testValidateZipFile_Zip64ForgedEocdInArchiveComment_NoSymlinkStillImports() throws IOException {
        File zip = tempDir.resolve("zip64-forged-eocd-valid.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            zos.putNextEntry(new ZipEntry("my-skill/SKILL.md"));
            zos.write("---\nname: my-skill\ndescription: zip64 forged eocd but harmless\n---"
                    .getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
            zos.setComment(forgedEndOfCentralDirectory(0, 0, 0) + "forged-eocd-padding");
        }
        byte[] zip64 = rewriteAsZip64(Files.readAllBytes(zip.toPath()));
        assertZip64Layout(zip64);
        Files.write(zip.toPath(), zip64);

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("my-skill", frontmatter.get("name"));
        assertEquals("zip64 forged eocd but harmless", frontmatter.get("description"));
    }

    /**
     * 正向：Windows 快捷方式等文件名（.lnk / .url / desktop.ini）不再被当作符号链接，
     * 带普通 Unix 模式（S_IFREG）的条目也不会误判 → 导入成功
     */
    @Test
    public void testValidateZipFile_ShortcutFileNamesNotTreatedAsSymlink() throws IOException {
        File zip = tempDir.resolve("shortcut-names.zip").toFile();
        // 一部分按 Windows 风格（external attributes 为 0），一部分带普通文件 Unix 模式
        String[] windowsStyleNames = {"shortcut.lnk", "link.url", "desktop.ini"};
        String[] unixStyleNames = {"my-skill/helper.link", "my-skill/tool.symlink"};
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            for (String name : windowsStyleNames) {
                zos.putNextEntry(new ZipEntry(name));
                zos.write(("content of " + name).getBytes(StandardCharsets.UTF_8));
                zos.closeEntry();
            }
            for (String name : unixStyleNames) {
                zos.putNextEntry(new ZipEntry(name));
                zos.write(("content of " + name).getBytes(StandardCharsets.UTF_8));
                zos.closeEntry();
            }

            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: shortcut names\n---\n# Shortcut".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        for (String name : unixStyleNames) {
            setEntryUnixMode(zip, name, UNIX_REGULAR_FILE_MODE | 0644);
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("my-skill", frontmatter.get("name"));
    }

    /**
     * 测试路径深度超过限制
     */
    @Test
    public void testValidateZipFile_DeepPath() {
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(deepPathFile);
        });
        assertEquals(StudioError.ZIP_PATH_TOO_DEEP, exception.getErrorCode());
    }

    /**
     * 测试ZIP条目数超过限制
     */
    @Test
    public void testValidateZipFile_EntryCountExceeded() throws IOException {
        File entryExceededFile = tempDir.resolve("many-entries.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(entryExceededFile);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            // 创建超过500个条目
            for (int i = 0; i < 501; i++) {
                ZipEntry entry = new ZipEntry("file" + i + ".txt");
                zos.putNextEntry(entry);
                zos.write(("content" + i).getBytes(StandardCharsets.UTF_8));
                zos.closeEntry();
            }
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(entryExceededFile);
        });
        assertEquals(StudioError.ZIP_FILE_COUNT_EXCEED_LIMIT, exception.getErrorCode());
    }

    /**
     * 测试缺少SKILL.md文件
     */
    @Test
    public void testValidateZipFile_MissingSkillMd() throws IOException {
        File missingSkillMd = tempDir.resolve("missing-skill.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(missingSkillMd);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry readmeEntry = new ZipEntry("missing-skill/README.md");
            zos.putNextEntry(readmeEntry);
            zos.write("Readme content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry entry1 = new ZipEntry("docs/file1.txt");
            zos.putNextEntry(entry1);
            zos.write("File content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry entry2 = new ZipEntry("docs/file2.txt");
            zos.putNextEntry(entry2);
            zos.write("File content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(missingSkillMd);
        });
        assertEquals(StudioError.FILES_NUMBER_DOES_NOT_MATCH, exception.getErrorCode());
    }

    /**
     * 测试无效的目录结构
     */
    @Test
    public void testValidateZipFile_InvalidDirectoryStructure() throws IOException {
        File invalidStructure = tempDir.resolve("invalid-structure.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(invalidStructure);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            // 创建两个子目录，都包含SKILL.md文件
            ZipEntry skillMd1 = new ZipEntry("dir1/SKILL.md");
            zos.putNextEntry(skillMd1);
            zos.write("---\nname: skill1\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd2 = new ZipEntry("dir2/SKILL.md");
            zos.putNextEntry(skillMd2);
            zos.write("---\nname: skill2\n---".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(invalidStructure);
        });
        assertEquals(StudioError.FILES_NUMBER_DOES_NOT_MATCH, exception.getErrorCode());
    }

    /**
     * 测试SKILL.md文件内容为空
     */
    @Test
    public void testValidateZipFile_EmptySkillMd() throws IOException {
        File emptySkillMd = tempDir.resolve("empty-skillmd.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(emptySkillMd);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry skillMdEntry = new ZipEntry("empty-skillmd/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            zos.write(new byte[0]);
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(emptySkillMd);
        });
        assertEquals(StudioError.NAME_FIELD_MISSING, exception.getErrorCode());
    }

    /**
     * 测试SKILL.md文件额外字段被忽略（白名单已移除）
     */
    @Test
    public void testValidateZipFile_InvalidSkillMdFields() throws IOException {
        File invalidFields = tempDir.resolve("invalid-fields.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(invalidFields);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry skillMdEntry = new ZipEntry("invalid-fields/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            String content = "---\nname: invalid-fields\ninvalid-field: not-allowed\nanother-bad-field: value\ndescription: test\n---";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(invalidFields));
        assertNotNull(frontmatter);
        assertEquals("invalid-fields", frontmatter.get("name"));
    }

    /**
     * 测试SKILL.md必填字段缺失
     */
    @Test
    public void testValidateZipFile_MissingRequiredFields() throws IOException {
        File missingFields = tempDir.resolve("missing-fields.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(missingFields);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry skillMdEntry = new ZipEntry("missing-fields/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            String invalidContent = "---\nlicense: MIT\nmetadata: {}\n---";
            zos.write(invalidContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(missingFields);
        });

        // 应该抛出缺少name或description字段异常
        assertTrue(exception.getErrorCode() == StudioError.NAME_FIELD_MISSING ||
                exception.getErrorCode() == StudioError.DESCRIPTION_FIELD_MISSING);
    }

    /**
     * 测试SKILL.md字段格式无效
     */
    @Test
    public void testValidateZipFile_InvalidNameFormat() throws IOException {
        File invalidName = tempDir.resolve("invalid-name.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(invalidName);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry skillMdEntry = new ZipEntry("invalid-name/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            String invalidContent = "---\nname: Invalid@Name\ndescription: Valid description\n---";
            zos.write(invalidContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(invalidName);
        });
        assertEquals(StudioError.NAME_FORMAT_MISMATCH, exception.getErrorCode());
    }

    /**
     * 测试SKILL.md字段长度超过限制
     */
    @Test
    public void testValidateZipFile_FieldLengthExceeded() throws IOException {
        File longName = tempDir.resolve("long-name.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(longName);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry skillMdEntry = new ZipEntry("long-name/SKILL.md");
            zos.putNextEntry(skillMdEntry);

            // 创建超过64字符的name
            String longNameContent = "---\nname: " + "a".repeat(65) + "\ndescription: Valid description\n---";
            zos.write(longNameContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(longName);
        });
        assertEquals(StudioError.NAME_FORMAT_MISMATCH, exception.getErrorCode());
    }

    /**
     * 测试SKILL.md description字段包含非法字符
     */
    @Test
    public void testValidateZipFile_InvalidDescription() throws IOException {
        File invalidDescription = tempDir.resolve("invalid-desc.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(invalidDescription);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry skillMdEntry = new ZipEntry("invalid-desc/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            String invalidContent = "---\nname: valid-name\ndescription: Invalid <description> with <tags>\n---";
            zos.write(invalidContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(invalidDescription);
        });
        assertEquals(StudioError.INVALID_CHARACTER, exception.getErrorCode());
    }

    /**
     * 测试SKILL.md compatibility字段长度超过限制
     */
    @Test
    public void testValidateZipFile_CompatibilityLengthExceeded() throws IOException {
        File longCompatibility = tempDir.resolve("long-comp.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(longCompatibility);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            ZipEntry skillMdEntry = new ZipEntry("long-comp/SKILL.md");
            zos.putNextEntry(skillMdEntry);

            // 创建超过500字符的compatibility
            String longCompContent = "---\nname: valid-name\ndescription: valid description\ncompatibility: " + "a".repeat(501) + "\n---";
            zos.write(longCompContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(longCompatibility);
        });
        assertEquals(StudioError.COMPATIBILITY_LENGTH_EXCEED, exception.getErrorCode());
    }

    // ==================== validateZipFile 返回 frontmatter 测试用例 ====================

    /**
     * 测试 validateZipFile 直接返回 frontmatter（取代原 getFrontmatter 静态变量方案）
     */
    @Test
    public void testValidateZipFile_ReturnsFrontmatter() {
        // 验证有效 ZIP 文件并直接获取返回的 frontmatter
        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(validZipFile));

        // 验证 frontmatter 不为空且字段正确
        assertNotNull(frontmatter);
        assertEquals("valid", frontmatter.get("name"));
        assertEquals("A valid skill", frontmatter.get("description"));
        assertEquals("MIT", frontmatter.get("license"));
    }

    // ====================  isZipFile 方法测试用例 ====================

    /**
     * 测试有效ZIP文件检测
     */
    @Test
    public void testIsZipFile_ValidZip() {
        assertTrue(ZipValidationUtils.isZipFile(validZipFile));
    }

    /**
     * 测试非ZIP文件检测
     */
    @Test
    public void testIsZipFile_NonZipFile() {
        assertFalse(ZipValidationUtils.isZipFile(nonZipFile));
    }

    /**
     * 测试空文件检测
     */
    @Test
    public void testIsZipFile_EmptyFile() {
        assertFalse(ZipValidationUtils.isZipFile(emptyFile));
    }

    /**
     * 测试不存在文件检测
     */
    @Test
    public void testIsZipFile_NonExistentFile() {
        File nonExistentFile = tempDir.resolve("nonexistent.zip").toFile();
        assertFalse(ZipValidationUtils.isZipFile(nonExistentFile));
    }

    // ==================== 边界条件测试 ====================

    /**
     * 测试文件非合法zip文件
     */
    @Test
    public void testValidateZipFile_InvalidZipStructure() throws IOException {
        File invalidZipFile = tempDir.resolve("invalid.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(invalidZipFile);
             BufferedOutputStream bos = new BufferedOutputStream(fos)) {

            // 写入非 ZIP 文件头的内容（例如普通文本）
            String invalidContent = "This is not a ZIP file";
            bos.write(invalidContent.getBytes(StandardCharsets.UTF_8));
        }

        // 预期触发异常（如不是有效的 ZIP 文件）
        assertThrows(AgentStudioException.class,
                () -> ZipValidationUtils.validateZipFile(invalidZipFile));
    }

    /**
     * 测试多个错误条件同时存在
     */
    @Test
    public void testValidateZipFile_MultipleErrors() throws IOException {
        File multipleErrorsFile = tempDir.resolve("multiple-errors.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(multipleErrorsFile);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            // 路径穿越
            ZipEntry traversalEntry = new ZipEntry("../evil.txt");
            zos.putNextEntry(traversalEntry);
            zos.write("evil content".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            // 嵌套ZIP
            ZipEntry nestedEntry = new ZipEntry("inner.zip");
            zos.putNextEntry(nestedEntry);
            zos.write("PK0304nested".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        // 应该首先捕获路径穿越错误
        AgentStudioException exception = assertThrows(AgentStudioException.class, () -> {
            ZipValidationUtils.validateZipFile(multipleErrorsFile);
        });
        assertEquals(StudioError.INSECURE_PATH, exception.getErrorCode());
    }

    /**
     * 测试正常边界值 - 所有条件都刚好满足限制
     */
    @Test
    public void testValidateZipFile_EdgeCaseAllLimits() throws IOException {
        File edgeCaseFile = tempDir.resolve("edge-skill.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(edgeCaseFile);
             ZipOutputStream zos = new ZipOutputStream(fos)) {

            for (int i = 0; i < 499; i++) {
                ZipEntry entry = new ZipEntry("file" + i + ".txt");
                zos.putNextEntry(entry);
                zos.write("small content".getBytes(StandardCharsets.UTF_8));
                zos.closeEntry();
            }

            // 添加SKILL.md
            ZipEntry skillMdEntry = new ZipEntry("edge-skill/SKILL.md");
            zos.putNextEntry(skillMdEntry);
            String skillMdContent = "---\nname: edge-skill\ndescription: Edge case skill\nlicense: MIT\nallowed-tools: []\nmetadata: {}\ncompatibility: " +
                    "a".repeat(499) + "\n---\n# Description";
            zos.write(skillMdContent.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        // 应该验证通过并返回 frontmatter
        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(edgeCaseFile));

        // 验证 frontmatter
        assertEquals("edge-skill", frontmatter.get("name"));
        assertEquals(499, frontmatter.get("compatibility").toString().length());
    }

    // ==================== 平铺包（flat layout）测试用例 ====================

    /**
     * 平铺包：根级 SKILL.md + 单个附属文件 → 校验通过
     */
    @Test
    public void testValidateZipFile_FlatLayout_WithMetaFile() throws IOException {
        File zip = tempDir.resolve("flat-meta.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry meta = new ZipEntry("_meta.json");
            zos.putNextEntry(meta);
            zos.write("{\"version\":\"1.0\"}".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: flat-skill\ndescription: A flat skill\nlicense: MIT\n---\n# Flat Skill".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("flat-skill", frontmatter.get("name"));
        assertEquals("A flat skill", frontmatter.get("description"));
    }

    /**
     * 平铺包：根级 SKILL.md + 多个附属子目录（scripts/ styles/ tests/）→ 校验通过
     */
    @Test
    public void testValidateZipFile_FlatLayout_MultipleSubFolders() throws IOException {
        File zip = tempDir.resolve("flat-multi.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry script = new ZipEntry("scripts/run.py");
            zos.putNextEntry(script);
            zos.write("print('hi')".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry style = new ZipEntry("styles/main.css");
            zos.putNextEntry(style);
            zos.write("body{}".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry test = new ZipEntry("tests/test.py");
            zos.putNextEntry(test);
            zos.write("assert True".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: multi-flat\ndescription: multi folder flat\n---\n# Multi".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("multi-flat", frontmatter.get("name"));
    }

    /**
     * 平铺包：zip 文件名与 name 字段不一致 → 校验通过（不比对 zip 文件名）
     */
    @Test
    public void testValidateZipFile_FlatLayout_ZipNameMismatch() throws IOException {
        // zip 文件名是 random-name.zip，但 SKILL.md name 是 my-flat-skill
        File zip = tempDir.resolve("random-name.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-flat-skill\ndescription: name mismatch test\n---\n# Skill".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        // 校验通过：平铺结构不比对 zip 文件名
        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("my-flat-skill", frontmatter.get("name"));
    }

    /**
     * 平铺包：含中文文件名 → 校验通过
     */
    @Test
    public void testValidateZipFile_FlatLayout_ChineseFilename() throws IOException {
        File zip = tempDir.resolve("flat-chinese.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry script = new ZipEntry("脚本/run.py");
            zos.putNextEntry(script);
            zos.write("print('中文')".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: chinese-flat\ndescription: 中文文件名测试\n---\n# 中文".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("chinese-flat", frontmatter.get("name"));
    }

    /**
     * 负向：平铺包根级 + 子目录同时含 SKILL.md → 抛 FILES_NUMBER_DOES_NOT_MATCH
     * 覆盖 §3.2.1 新增校验
     */
    @Test
    public void testValidateZipFile_FlatLayout_RootAndChildBothHaveSkillMd() throws IOException {
        File zip = tempDir.resolve("flat-dup.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry rootSkillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(rootSkillMd);
            zos.write("---\nname: root-skill\ndescription: root\n---\n# Root".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry subSkillMd = new ZipEntry("subdir/SKILL.md");
            zos.putNextEntry(subSkillMd);
            zos.write("---\nname: sub-skill\ndescription: sub\n---\n# Sub".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(zip));
        assertEquals(StudioError.FILES_NUMBER_DOES_NOT_MATCH, exception.getErrorCode());
    }

    /**
     * 平铺包：根级带 frontmatter 的 SKILL.md + 子目录不带 frontmatter 的同名 SKILL.md → 校验通过
     * 覆盖 ima-skills 等多模块聚合包场景（子目录的 SKILL.md 只是普通说明文档）
     */
    @Test
    public void testValidateZipFile_FlatLayout_RootSkillMdWithChildPlainSkillMd() throws IOException {
        File zip = tempDir.resolve("flat-multi-module.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            // 根级 SKILL.md — 带 frontmatter（真正的 skill 定义）
            ZipEntry rootSkillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(rootSkillMd);
            zos.write("---\nname: ima-skill\ndescription: IMA skill with sub-module docs\n---\n# IMA Skill".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            // 子目录 SKILL.md — 不带 frontmatter（普通说明文档）
            ZipEntry notesSkillMd = new ZipEntry("notes/SKILL.md");
            zos.putNextEntry(notesSkillMd);
            zos.write("# Notes Module\nPlain markdown doc, not a skill definition.".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry kbSkillMd = new ZipEntry("knowledge-base/SKILL.md");
            zos.putNextEntry(kbSkillMd);
            zos.write("# Knowledge Base Module\nAlso a plain markdown doc.".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            // 附属脚本
            ZipEntry script = new ZipEntry("ima_api.cjs");
            zos.putNextEntry(script);
            zos.write("// api script".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("ima-skill", frontmatter.get("name"));
        assertEquals("IMA skill with sub-module docs", frontmatter.get("description"));
    }

    /**
     * block scalar: description: | 多行内容（literal，保留换行语义转为描述）
     */
    @Test
    public void testValidateZipFile_BlockScalarLiteral() throws IOException {
        File zip = tempDir.resolve("block-literal.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\nname: block-skill\ndescription: |\n  First paragraph.\n  Second paragraph.\n---\n# Skill";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("block-skill", frontmatter.get("name"));
        String desc = frontmatter.get("description").toString();
        assertTrue(desc.contains("First paragraph."), "description should contain first paragraph");
        assertTrue(desc.contains("Second paragraph."), "description should contain second paragraph");
    }

    /**
     * block scalar: description: > 多行内容（folded，换行合并为空格）
     */
    @Test
    public void testValidateZipFile_BlockScalarFolded() throws IOException {
        File zip = tempDir.resolve("block-folded.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\nname: folded-skill\ndescription: >\n  Line one.\n  Line two.\n---\n# Skill";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("folded-skill", frontmatter.get("name"));
        String desc = frontmatter.get("description").toString();
        assertTrue(desc.contains("Line one."), "description should contain line one");
        assertTrue(desc.contains("Line two."), "description should contain line two");
    }

    /**
     * block scalar: description: >- 带 chomping indicator
     */
    @Test
    public void testValidateZipFile_BlockScalarChompingIndicator() throws IOException {
        File zip = tempDir.resolve("block-chomp.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\nname: chomp-skill\ndescription: >-\n  Stripped content here.\n---\n# Skill";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("chomp-skill", frontmatter.get("name"));
        assertEquals("Stripped content here.", frontmatter.get("description"));
    }

    /**
     * block scalar: CRLF 换行下空行不截断 block 内容
     */
    @Test
    public void testValidateZipFile_BlockScalarCRLF() throws IOException {
        File zip = tempDir.resolve("block-crlf.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\r\nname: crlf-skill\r\ndescription: |\r\n  Para one.\r\n\r\n  Para two.\r\n---\r\n# Skill";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("crlf-skill", frontmatter.get("name"));
        String desc = frontmatter.get("description").toString();
        assertTrue(desc.contains("Para one."), "description should contain para one");
        assertTrue(desc.contains("Para two."), "description should contain para two after blank line");
    }

    /**
     * 负向：平铺包多个子目录同时含 SKILL.md（无根级 SKILL.md）→ 抛 FILES_NUMBER_DOES_NOT_MATCH
     */
    @Test
    public void testValidateZipFile_MultipleSubFoldersWithSkillMd() throws IOException {
        File zip = tempDir.resolve("multi-sub-skillmd.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry s1 = new ZipEntry("dir1/SKILL.md");
            zos.putNextEntry(s1);
            zos.write("---\nname: skill1\ndescription: s1\n---\n# s1".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry s2 = new ZipEntry("dir2/SKILL.md");
            zos.putNextEntry(s2);
            zos.write("---\nname: skill2\ndescription: s2\n---\n# s2".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(zip));
        assertEquals(StudioError.FILES_NUMBER_DOES_NOT_MATCH, exception.getErrorCode());
    }

    /**
     * 正向：单文件夹结构 + 根级额外非空目录（assets/ + my-skill/SKILL.md）→ 校验通过，原样入库。
     * 旧规则因详情页 openSkillMd 假定 innerData[0] 为 skill 目录而拒绝；
     * 详情页已改为递归查找 SKILL.md，此处不再限制根级额外目录。
     */
    @Test
    public void testValidateZipFile_SingleFolderWithExtraRootDir() throws IOException {
        File zip = tempDir.resolve("extra-root-dir.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            // 额外的非空目录（字母序在 my-skill 之前）
            ZipEntry asset = new ZipEntry("assets/style.css");
            zos.putNextEntry(asset);
            zos.write("body{}".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            // 根级额外文件
            ZipEntry readme = new ZipEntry("README.md");
            zos.putNextEntry(readme);
            zos.write("# Readme".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            // 含 SKILL.md 的目录
            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: extra\n---\n# Extra".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("my-skill", frontmatter.get("name"));
        assertEquals("extra", frontmatter.get("description"));
    }

    /**
     * 正向：SKILL.md 位于深层子目录 a/b/SKILL.md，且目录名与 name 不一致 → 校验通过，name 取 frontmatter。
     * 旧规则要求 SKILL.md 必须是 baseDir 直接子目录且目录名等于 name，现已放宽。
     */
    @Test
    public void testValidateZipFile_DeepSkillMd_NameMismatch() throws IOException {
        File zip = tempDir.resolve("deep-skillmd.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry deep = new ZipEntry("a/b/SKILL.md");
            zos.putNextEntry(deep);
            zos.write("---\nname: my-skill\ndescription: deep\n---\n# Deep".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry script = new ZipEntry("a/b/scripts/run.py");
            zos.putNextEntry(script);
            zos.write("print('deep')".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("my-skill", frontmatter.get("name"));
        assertEquals("deep", frontmatter.get("description"));
    }

    /**
     * 正向：单文件夹结构目录名与 name 不一致（my-skill/SKILL.md，name=other-name）→ 校验通过，
     * 不再抛 NAME_FORMAT_MISMATCH
     */
    @Test
    public void testValidateZipFile_DirectoryNameMismatch() throws IOException {
        File zip = tempDir.resolve("dir-name-mismatch.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: other-name\ndescription: dir name mismatch\n---\n# Mismatch".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("other-name", frontmatter.get("name"));
    }

    /**
     * 正向：frontmatter 含 YAML 列表与嵌套对象（列表项带行内冒号）→ 校验通过，name/description 正确。
     * 旧的手写解析会把未缩进的 {@code - https://...} 当成字段名 "- https"，SnakeYAML 解析后不再有该问题。
     */
    @Test
    public void testValidateZipFile_FrontmatterWithYamlListAndNesting() throws IOException {
        File zip = tempDir.resolve("yaml-list.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("list-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\n"
                    + "name: list-skill\n"
                    + "description: has list\n"
                    + "allowed-tools:\n"
                    + "  - https://example.com/tool\n"
                    + "metadata:\n"
                    + "  author: demo\n"
                    + "---\n"
                    + "# List";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("list-skill", frontmatter.get("name"));
        assertEquals("has list", frontmatter.get("description"));
        // 列表与嵌套对象按结构解析，而不是被截断成字符串
        assertEquals(List.of("https://example.com/tool"), frontmatter.get("allowed-tools"));
        assertEquals(Map.of("author", "demo"), frontmatter.get("metadata"));
    }

    /**
     * 正向：未缩进的顶层列表项（- https://...）不再被当成字段名；引号包裹的 name/description 去掉引号
     */
    @Test
    public void testValidateZipFile_FrontmatterWithTopLevelListAndQuotedValues() throws IOException {
        File zip = tempDir.resolve("yaml-quoted.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("quoted-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\n"
                    + "name: \"quoted-skill\"\n"
                    + "description: 'Single quoted: description'\n"
                    + "keywords:\n"
                    + "- alpha\n"
                    + "- beta\n"
                    + "---\n"
                    + "# Quoted";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("quoted-skill", frontmatter.get("name"));
        assertEquals("Single quoted: description", frontmatter.get("description"));
        assertEquals(List.of("alpha", "beta"), frontmatter.get("keywords"));
    }

    /**
     * 正向：frontmatter 不是严格合法的 YAML（未加引号的 description 含 ": "）→ 回退逐行解析，
     * 仍能取到 name/description，不因更换解析器而新增拒绝
     */
    @Test
    public void testValidateZipFile_FrontmatterNotStrictYaml_FallbackToLineParsing() throws IOException {
        File zip = tempDir.resolve("yaml-lenient.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("lenient-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\nname: lenient-skill\ndescription: Use when: the frontmatter is not strict YAML\nlicense: MIT\n---\n# Lenient";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("lenient-skill", frontmatter.get("name"));
        assertEquals("Use when: the frontmatter is not strict YAML", frontmatter.get("description"));
        assertEquals("MIT", frontmatter.get("license"));
    }

    /**
     * 正向：frontmatter 含危险 tag（!!javax.script.ScriptEngineManager）→ SafeConstructor 拒绝反序列化，
     * 回退逐行解析后 name/description 仍可用，且不会实例化任意对象
     */
    @Test
    public void testValidateZipFile_FrontmatterWithDangerousTag_NotDeserialized() throws IOException {
        File zip = tempDir.resolve("yaml-danger-tag.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("tagged-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            String content = "---\nname: tagged-skill\ndescription: has dangerous tag\npayload: !!javax.script.ScriptEngineManager [!!java.net.URLClassLoader [[]]]\n---\n# Tagged";
            zos.write(content.getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("tagged-skill", frontmatter.get("name"));
        assertEquals("has dangerous tag", frontmatter.get("description"));
        // 未发生任意对象反序列化：payload 只是回退逐行解析得到的字符串
        Object payload = frontmatter.get("payload");
        assertNotNull(payload);
        assertTrue(payload instanceof String);
        assertTrue(payload.toString().startsWith("!!javax.script.ScriptEngineManager"));
    }

    /**
     * 正向：多份带 frontmatter 的 SKILL.md 分布在不同深度（a/SKILL.md 与 a/b/SKILL.md）→ 取路径最浅的一份
     */
    @Test
    public void testValidateZipFile_MultipleSkillMdAtDifferentDepth_PicksShallowest() throws IOException {
        File zip = tempDir.resolve("multi-depth.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry shallow = new ZipEntry("a/SKILL.md");
            zos.putNextEntry(shallow);
            zos.write("---\nname: shallow-skill\ndescription: shallow\n---\n# Shallow".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry deep = new ZipEntry("a/b/SKILL.md");
            zos.putNextEntry(deep);
            zos.write("---\nname: deep-skill\ndescription: deep\n---\n# Deep".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("shallow-skill", frontmatter.get("name"));
    }

    /**
     * 负向：多个相同最短深度、且都带 frontmatter 的 SKILL.md（x/a/SKILL.md 与 x/b/SKILL.md）→ 歧义，拒绝
     */
    @Test
    public void testValidateZipFile_MultipleSkillMdAtSameDepth_Ambiguous() throws IOException {
        File zip = tempDir.resolve("same-depth.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry s1 = new ZipEntry("x/a/SKILL.md");
            zos.putNextEntry(s1);
            zos.write("---\nname: skill-a\ndescription: a\n---\n# a".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry s2 = new ZipEntry("x/b/SKILL.md");
            zos.putNextEntry(s2);
            zos.write("---\nname: skill-b\ndescription: b\n---\n# b".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.validateZipFile(zip));
        assertEquals(StudioError.FILES_NUMBER_DOES_NOT_MATCH, exception.getErrorCode());
    }

    /**
     * 正向：根级 SKILL.md 不带 frontmatter、子目录带 frontmatter → 回落选用子目录那份，
     * 且 repackIfFlat 不按平铺包重打包（返回原 zip）
     */
    @Test
    public void testValidateZipFile_RootPlainSkillMdWithChildFrontmatter_FallsBackToChild() throws IOException {
        File zip = tempDir.resolve("root-plain.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry rootSkillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(rootSkillMd);
            zos.write("# Aggregated skills\nSee sub/SKILL.md.".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry childSkillMd = new ZipEntry("sub/SKILL.md");
            zos.putNextEntry(childSkillMd);
            zos.write("---\nname: sub-skill\ndescription: child\n---\n# Sub".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("sub-skill", frontmatter.get("name"));
        assertEquals("child", frontmatter.get("description"));

        assertSame(zip, ZipValidationUtils.repackIfFlat(zip, "sub-skill"));
    }

    /**
     * 正向：macOS 打包元数据（__MACOSX/、._*、.DS_Store）跳过结构判定，也不当作符号链接 → 导入成功
     */
    @Test
    public void testValidateZipFile_MacOsMetadataIgnored() throws IOException {
        File zip = tempDir.resolve("macos-metadata.zip").toFile();
        // Finder 归档压缩时常见的元数据条目（目录条目 + AppleDouble 资源分叉）
        String[] macOsMetadataEntries = {
            "__MACOSX/",
            "__MACOSX/._my-skill",
            "__MACOSX/my-skill/",
            "__MACOSX/my-skill/._SKILL.md",
            "__MACOSX/my-skill/._helper.py",
            ".DS_Store",
            "my-skill/",
            "my-skill/.DS_Store",
            "my-skill/._SKILL.md",
            "my-skill/._helper.py",
        };
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            for (String name : macOsMetadataEntries) {
                zos.putNextEntry(new ZipEntry(name));
                if (!name.endsWith("/")) {
                    zos.write("\u0000\u0005\u0016\u0007AppleDouble".getBytes(StandardCharsets.UTF_8));
                }
                zos.closeEntry();
            }

            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: mac\n---\n# Mac".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        // macOS 生成的条目带 Unix 模式（普通文件 0100644 / 目录 040755），均非符号链接
        for (String name : macOsMetadataEntries) {
            setEntryUnixMode(zip, name, name.endsWith("/") ? UNIX_DIRECTORY_MODE | 0755 : UNIX_REGULAR_FILE_MODE | 0644);
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("my-skill", frontmatter.get("name"));
        assertEquals("mac", frontmatter.get("description"));
    }

    /**
     * 正向：__MACOSX/ 下即使存在带 frontmatter 的 SKILL.md（name 不同），也不参与歧义判定 → 导入成功
     */
    @Test
    public void testValidateZipFile_MacOsMetadataSkillMdNotTreatedAsCandidate() throws IOException {
        File zip = tempDir.resolve("macos-decoy.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry decoy = new ZipEntry("__MACOSX/SKILL.md");
            zos.putNextEntry(decoy);
            zos.write("---\nname: decoy-skill\ndescription: decoy\n---\n# Decoy".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: real\n---\n# Real".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertNotNull(frontmatter);
        assertEquals("my-skill", frontmatter.get("name"));
    }

    /**
     * 正向：平铺根级 SKILL.md + macOS 元数据 → 校验通过并重打包为 {name}/ 结构（元数据原样保留）
     */
    @Test
    public void testValidateZipFile_FlatLayout_WithMacOsMetadata() throws IOException {
        File zip = tempDir.resolve("flat-mac.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: flat-mac\ndescription: flat with mac metadata\n---\n# Flat Mac".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            zos.putNextEntry(new ZipEntry("._SKILL.md"));
            zos.write("AppleDouble".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            zos.putNextEntry(new ZipEntry("__MACOSX/._SKILL.md"));
            zos.write("AppleDouble".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }
        setEntryUnixMode(zip, "._SKILL.md", UNIX_REGULAR_FILE_MODE | 0644);
        setEntryUnixMode(zip, "__MACOSX/._SKILL.md", UNIX_REGULAR_FILE_MODE | 0644);

        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("flat-mac", frontmatter.get("name"));
    }

    /**
     * repackIfFlat 只处理真正的平铺根级 SKILL.md：
     * assets/ + my-skill/SKILL.md、a/b/SKILL.md 等非平铺结构返回原 zip（引用相等），不破坏原结构
     */
    @Test
    public void testRepackIfFlat_ExtraRootDirOrDeepSkillMd_ReturnsOriginal() throws IOException {
        File extraRootDirZip = tempDir.resolve("repack-extra-root.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(extraRootDirZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry asset = new ZipEntry("assets/style.css");
            zos.putNextEntry(asset);
            zos.write("body{}".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: extra\n---\n# Extra".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        File deepZip = tempDir.resolve("repack-deep.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(deepZip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry deep = new ZipEntry("a/b/SKILL.md");
            zos.putNextEntry(deep);
            zos.write("---\nname: my-skill\ndescription: deep\n---\n# Deep".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        assertSame(extraRootDirZip, ZipValidationUtils.repackIfFlat(extraRootDirZip, "my-skill"));
        assertSame(deepZip, ZipValidationUtils.repackIfFlat(deepZip, "my-skill"));
        assertEquals(List.of("assets/style.css", "my-skill/SKILL.md"), listZipEntries(extraRootDirZip));
        assertEquals(List.of("a/b/SKILL.md"), listZipEntries(deepZip));
    }

    /**
     * 负向：平铺包根级存在与 skillName 同名的<b>文件</b>（非目录）
     * → repackIfFlat 在 Files.createDirectories 时抛 FileAlreadyExistsException
     * → 显式捕获并返回 NAME_FORMAT_MISMATCH（而非泛化的 RESOURCE_READER_ERROR）。
     * 覆盖意见 H：避免错误码误导排错。
     */
    @Test
    public void testRepackIfFlat_FlatLayout_RootConflictFileName() throws IOException {
        File zip = tempDir.resolve("repack-conflict.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            // 根级同名文件（非目录）
            ZipEntry conflict = new ZipEntry("my-skill");
            zos.putNextEntry(conflict);
            zos.write("not a directory".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: conflict\n---\n# Conflict".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        // 先校验通过（validateDirectoryStructure 不拦截同名文件）
        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("my-skill", frontmatter.get("name"));

        // 重打包阶段应抛 NAME_FORMAT_MISMATCH
        AgentStudioException exception = assertThrows(AgentStudioException.class, () ->
                ZipValidationUtils.repackIfFlat(zip, "my-skill"));
        assertEquals(StudioError.NAME_FORMAT_MISMATCH, exception.getErrorCode());
    }

    /**
     * 边缘场景：单字符 skillName（如 "a"）→ tempPrefix = "a-" 长度 2 < 3
     * → repackIfFlat 补足到 "skill-a-" 后正常创建临时文件，重打包成功。
     * 覆盖意见 Medium Priority #123：Files.createTempFile 前缀长度要求 ≥ 3 字符。
     */
    @Test
    public void testRepackIfFlat_FlatLayout_SingleCharName() throws IOException {
        File zip = tempDir.resolve("repack-single-char.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: a\ndescription: single char\n---\n# Single".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        File repacked = ZipValidationUtils.repackIfFlat(zip, "a");
        try {
            assertNotNull(repacked);
            assertTrue(repacked.exists());
            List<String> entries = listZipEntries(repacked);
            assertTrue(entries.contains("a/SKILL.md"));
        } finally {
            if (repacked != zip && repacked.exists()) {
                repacked.delete();
            }
        }
    }

    // ==================== repackIfFlat 方法测试用例 ====================

    /**
     * 平铺包重打包：输入根级 SKILL.md + _meta.json，输出 zip 解压后为 {name}/SKILL.md + {name}/_meta.json
     */
    @Test
    public void testRepackIfFlat_FlatLayout() throws IOException {
        File zip = tempDir.resolve("repack-flat.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry meta = new ZipEntry("_meta.json");
            zos.putNextEntry(meta);
            zos.write("{\"v\":\"1\"}".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: repack-skill\ndescription: repack test\n---\n# Repack".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        File repacked = ZipValidationUtils.repackIfFlat(zip, "repack-skill");
        try {
            assertNotNull(repacked);
            assertTrue(repacked.exists());
            // 验证解压后条目为 {name}/SKILL.md + {name}/_meta.json
            List<String> entries = listZipEntries(repacked);
            assertTrue(entries.contains("repack-skill/SKILL.md"));
            assertTrue(entries.contains("repack-skill/_meta.json"));
            // 不应有根级 SKILL.md
            assertFalse(entries.contains("SKILL.md"));
        } finally {
            if (repacked != zip && repacked.exists()) {
                repacked.delete();
            }
        }
    }

    /**
     * 多文件夹平铺包重打包：输出 {name}/SKILL.md + {name}/scripts/run.py
     */
    @Test
    public void testRepackIfFlat_MultiFolderFlat() throws IOException {
        File zip = tempDir.resolve("repack-multi.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry script = new ZipEntry("scripts/run.py");
            zos.putNextEntry(script);
            zos.write("print(1)".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: multi-repack\ndescription: multi\n---\n# Multi".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        File repacked = ZipValidationUtils.repackIfFlat(zip, "multi-repack");
        try {
            List<String> entries = listZipEntries(repacked);
            assertTrue(entries.contains("multi-repack/SKILL.md"));
            assertTrue(entries.contains("multi-repack/scripts/run.py"));
        } finally {
            if (repacked != zip && repacked.exists()) {
                repacked.delete();
            }
        }
    }

    /**
     * 重打包后中文文件名无乱码
     */
    @Test
    public void testRepackIfFlat_ChineseFilename() throws IOException {
        File zip = tempDir.resolve("repack-chinese.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry script = new ZipEntry("脚本/run.py");
            zos.putNextEntry(script);
            zos.write("print('中文')".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: chinese-repack\ndescription: 中文\n---\n# 中文".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        File repacked = ZipValidationUtils.repackIfFlat(zip, "chinese-repack");
        try {
            List<String> entries = listZipEntries(repacked);
            assertTrue(entries.contains("chinese-repack/SKILL.md"));
            assertTrue(entries.contains("chinese-repack/脚本/run.py"));
        } finally {
            if (repacked != zip && repacked.exists()) {
                repacked.delete();
            }
        }
    }

    /**
     * 单文件夹包（回归）：repackIfFlat 返回原 zipFile（引用相等 ==）
     */
    @Test
    public void testRepackIfFlat_SingleFolder_ReturnsOriginal() throws IOException {
        File zip = tempDir.resolve("repack-single.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry skillMd = new ZipEntry("my-skill/SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: single\n---\n# Single".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        // 单文件夹结构：返回值应与入参引用相等
        File result = ZipValidationUtils.repackIfFlat(zip, "my-skill");
        assertSame(zip, result);
    }

    /**
     * 边缘场景：平铺包根级存在与 skillName 同名子目录（SKILL.md + my-skill/helper.py，name=my-skill）
     * 预期：校验通过；重打包后为 my-skill/SKILL.md + my-skill/helper.py
     */
    @Test
    public void testRepackIfFlat_FlatLayout_WithSameNameSubFolder() throws IOException {
        File zip = tempDir.resolve("repack-edge.zip").toFile();
        try (FileOutputStream fos = new FileOutputStream(zip);
             ZipOutputStream zos = new ZipOutputStream(fos)) {
            ZipEntry helper = new ZipEntry("my-skill/helper.py");
            zos.putNextEntry(helper);
            zos.write("helper".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();

            ZipEntry skillMd = new ZipEntry("SKILL.md");
            zos.putNextEntry(skillMd);
            zos.write("---\nname: my-skill\ndescription: edge\n---\n# Edge".getBytes(StandardCharsets.UTF_8));
            zos.closeEntry();
        }

        // 先验证校验通过
        Map<String, Object> frontmatter = assertDoesNotThrow(() -> ZipValidationUtils.validateZipFile(zip));
        assertEquals("my-skill", frontmatter.get("name"));

        // 重打包后为 my-skill/SKILL.md + my-skill/helper.py
        File repacked = ZipValidationUtils.repackIfFlat(zip, "my-skill");
        try {
            List<String> entries = listZipEntries(repacked);
            assertTrue(entries.contains("my-skill/SKILL.md"));
            assertTrue(entries.contains("my-skill/helper.py"));
        } finally {
            if (repacked != zip && repacked.exists()) {
                repacked.delete();
            }
        }
    }

    // ==================== 并发测试 ====================

    /**
     * 并发调用 validateZipFile：N 个线程并发导入 N 个不同 skill，
     * 每个线程拿到的 frontmatter 与各自包内 SKILL.md 一致
     * 覆盖 §3.2.4 frontmatter 静态变量线程安全修复
     */
    @Test
    public void testValidateZipFile_ConcurrentThreads_GetCorrectFrontmatter() throws Exception {
        int threadCount = 8;
        ExecutorService pool = Executors.newFixedThreadPool(threadCount);
        try {
            // 为每个线程创建一个独立的平铺包，name 各不相同
            ConcurrentHashMap<Integer, String> actualNames = new ConcurrentHashMap<>();
            List<Future<Void>> futures = new ArrayList<>();
            for (int i = 0; i < threadCount; i++) {
                final int idx = i;
                final String skillName = "skill-" + idx;
                Callable<Void> task = () -> {
                    File zip = tempDir.resolve("concurrent-" + idx + "-" + UUID.randomUUID() + ".zip").toFile();
                    try (FileOutputStream fos = new FileOutputStream(zip);
                         ZipOutputStream zos = new ZipOutputStream(fos)) {
                        ZipEntry skillMd = new ZipEntry("SKILL.md");
                        zos.putNextEntry(skillMd);
                        zos.write(("---\nname: " + skillName + "\ndescription: concurrent " + idx + "\n---\n# " + skillName)
                                .getBytes(StandardCharsets.UTF_8));
                        zos.closeEntry();
                    }

                    // 模拟并发：多线程同时调用 validateZipFile
                    Map<String, Object> frontmatter = ZipValidationUtils.validateZipFile(zip);
                    actualNames.put(idx, frontmatter.get("name").toString());

                    // 清理
                    zip.delete();
                    return null;
                };
                futures.add(pool.submit(task));
            }

            // 等待全部完成，任意一个失败立即抛出
            for (Future<Void> f : futures) {
                f.get();
            }

            // 断言每个线程拿到各自的 name
            for (int i = 0; i < threadCount; i++) {
                assertEquals("skill-" + i, actualNames.get(i),
                        "线程 " + i + " 拿到了错误的 frontmatter（线程安全回归）");
            }
        } finally {
            pool.shutdown();
            assertTrue(pool.awaitTermination(30, TimeUnit.SECONDS));
        }
    }

    // ==================== 辅助方法 ====================

    /**
     * 列出 zip 文件中所有条目名（用于重打包结果断言）
     */
    private List<String> listZipEntries(File zipFile) throws IOException {
        List<String> result = new ArrayList<>();
        try (ZipFile zf = new ZipFile(zipFile)) {
            Enumeration<? extends ZipEntry> entries = zf.entries();
            while (entries.hasMoreElements()) {
                ZipEntry entry = entries.nextElement();
                if (!entry.isDirectory()) {
                    result.add(entry.getName());
                }
            }
        } catch (java.util.zip.ZipException e) {
            // GBK 回退
            try (ZipFile zf = new ZipFile(zipFile, java.nio.charset.Charset.forName("GBK"))) {
                Enumeration<? extends ZipEntry> entries = zf.entries();
                while (entries.hasMoreElements()) {
                    ZipEntry entry = entries.nextElement();
                    if (!entry.isDirectory()) {
                        result.add(entry.getName());
                    }
                }
            }
        }
        return result;
    }

}
