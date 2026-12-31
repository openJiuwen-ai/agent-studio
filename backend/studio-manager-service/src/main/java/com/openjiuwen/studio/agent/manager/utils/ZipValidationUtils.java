/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.utils;

import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import lombok.extern.slf4j.Slf4j;
import org.yaml.snakeyaml.LoaderOptions;
import org.yaml.snakeyaml.Yaml;
import org.yaml.snakeyaml.constructor.SafeConstructor;

import java.io.BufferedInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipException;
import java.util.zip.ZipFile;
import java.util.zip.ZipOutputStream;

/**
 * ZIP包校验工具类
 * 用于校验skill制品包（ZIP）的安全性、大小以及SKILL.md文件的内容。
 *
 * <p>结构限制对齐 Claude Agent Skills 规范：只需存在 SKILL.md 且 frontmatter 必填 name、description，
 * 不强制目录名与 name 一致，也不因顶层额外文件/目录或更深层级而拒绝；
 * 大小、条目数、路径深度、路径穿越、嵌套 ZIP、符号链接等安全类校验保持不变。</p>
 */
@Slf4j
public class ZipValidationUtils {

    private static ZipFile openZipFile(File zipFile) throws IOException {
        try {
            return new ZipFile(zipFile);
        } catch (ZipException e) {
            return new ZipFile(zipFile, Charset.forName("GBK"));
        }
    }

    private static final long MAX_ZIP_SIZE = 10L * 1024 * 1024; // 10MB

    private static final long MAX_EXTRACTED_SIZE = 100L * 1024 * 1024; // 100MB

    private static final int MAX_ENTRY_COUNT = 500;

    private static final int MAX_DEPTH = 10;

    private static final Pattern NAME_PATTERN = Pattern.compile("^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$");

    private static final Pattern DESCRIPTION_PATTERN = Pattern.compile("^[^<]+$");

    private static final String SKILL_MD_FILE_NAME = "SKILL.md";

    private static final String FIELD_NAME = "name";

    private static final String FIELD_DESCRIPTION = "description";

    private static final String FIELD_COMPATIBILITY = "compatibility";

    /**
     * Unix 文件类型位（S_IFMT）与符号链接类型（S_IFLNK），位于 ZIP 中央目录条目 external attributes 的高 16 位
     */
    private static final int UNIX_FILE_TYPE_MASK = 0170000;

    private static final int UNIX_SYMLINK_FILE_TYPE = 0120000;

    /**
     * ZIP 中央目录结构常量（PKWARE APPNOTE）。JDK 的 {@link java.util.zip.ZipEntry} 不暴露 external attributes，
     * 符号链接检测需直接解析中央目录：End of Central Directory 记录位于文件尾部，其前方是 Central Directory File Header 列表。
     */
    private static final long END_OF_CENTRAL_DIR_SIGNATURE = 0x06054b50L;

    private static final long CENTRAL_DIR_HEADER_SIGNATURE = 0x02014b50L;

    private static final long ZIP64_END_OF_CENTRAL_DIR_SIGNATURE = 0x06064b50L;

    private static final int END_OF_CENTRAL_DIR_MIN_LENGTH = 22;

    private static final int END_OF_CENTRAL_DIR_MAX_COMMENT_LENGTH = 0xFFFF;

    private static final int END_OF_CENTRAL_DIR_OFFSET_ENTRY_COUNT = 10;

    private static final int END_OF_CENTRAL_DIR_OFFSET_CEN_SIZE = 12;

    private static final int END_OF_CENTRAL_DIR_OFFSET_CEN_OFFSET = 16;

    private static final int END_OF_CENTRAL_DIR_OFFSET_COMMENT_LENGTH = 20;

    private static final int ZIP64_END_OF_CENTRAL_DIR_FIXED_LENGTH = 56;

    private static final int ZIP64_END_OF_CENTRAL_DIR_OFFSET_ENTRY_COUNT = 32;

    private static final int ZIP64_END_OF_CENTRAL_DIR_OFFSET_CEN_SIZE = 40;

    private static final int ZIP64_END_OF_CENTRAL_DIR_OFFSET_CEN_OFFSET = 48;

    private static final int ZIP64_END_OF_CENTRAL_DIR_LOCATOR_LENGTH = 20;

    private static final int CENTRAL_DIR_HEADER_FIXED_LENGTH = 46;

    private static final int CEN_OFFSET_NAME_LENGTH = 28;

    private static final int CEN_OFFSET_EXTRA_LENGTH = 30;

    private static final int CEN_OFFSET_COMMENT_LENGTH = 32;

    private static final int CEN_OFFSET_EXTERNAL_ATTRIBUTES = 38;

    /**
     * macOS 打包元数据：资源分叉目录 __MACOSX/、AppleDouble 文件 ._xxx、Finder 信息文件 .DS_Store
     */
    private static final String MACOSX_RESOURCE_FORK_DIR = "__MACOSX";

    private static final String MACOSX_APPLE_DOUBLE_PREFIX = "._";

    private static final String MACOSX_FINDER_INFO_FILE = ".DS_Store";


    /**
     * 校验ZIP包并返回解析后的 frontmatter。
     *
     * <p>本方法不再依赖静态变量传递 frontmatter，避免并发导入时被其他线程覆盖。
     * 调用方可直接通过返回值获取 SKILL.md 中的 name/description 等字段。</p>
     *
     * @param zipFile ZIP文件
     * @return 解析后的 frontmatter
     * @throws AgentStudioException 校验失败时抛出异常
     */
    public static Map<String, Object> validateZipFile(File zipFile) {
        // 1. 文件格式检查
        validateFileFormat(zipFile);

        // 2. 文件大小检查
        validateFileSize(zipFile);

        // 3. ZIP安全检查
        validateZipSecurity(zipFile);

        // 4. 解压后内容检查（内部解析 frontmatter 并返回）
        return validateExtractedContent(zipFile);
    }

    /**
     * 验证文件格式
     */
    private static void validateFileFormat(File zipFile) {
        if (!zipFile.exists() || !zipFile.isFile()) {
            log.error("The file does not exist or is not a file: {}", zipFile.getAbsolutePath());
            throw new AgentStudioException(StudioError.ILLEGAL_FILE);
        }

        // Magic Number检查 (ZIP文件头特征)
        if (!isZipFile(zipFile)) {
            log.error("Invalid file type.");
            throw new AgentStudioException(StudioError.ILLEGAL_FILE_TYPE);
        }
    }

    /**
     * 验证ZIP文件的Magic Number
     */
    public static boolean isZipFile(File zipFile) {
        try (FileInputStream fis = new FileInputStream(zipFile);
             BufferedInputStream bis = new BufferedInputStream(fis)) {

            byte[] header = new byte[4];
            int bytesRead = bis.read(header);

            // ZIP文件头签名: 0x50 0x4B 0x03 0x04
            return isValidZipHeader(header, bytesRead);
        } catch (IOException e) {
            log.error("Failed to check the magic number of the ZIP file: {}", e.getMessage(), e);
            return false;
        }
    }

    /**
     * 验证 SKILL 解压前文件大小
     */
    private static void validateFileSize(File zipFile) {
        long fileSize = zipFile.length();
        if (fileSize > MAX_ZIP_SIZE) {
            log.error("The file size exceeds the limit: {}", fileSize);
            throw new AgentStudioException(StudioError.SKILL_SIZE_EXCEED_LIMIT);
        }
    }

    /**
     * 验证ZIP安全性
     */
    private static void validateZipSecurity(File zipFile) {
        try (ZipFile zip = openZipFile(zipFile)) {
            Enumeration<? extends ZipEntry> entries = zip.entries();

            int entryCount = 0;
            long totalSize = 0L;
            Map<String, Integer> pathDepthMap = new HashMap<>();

            while (entries.hasMoreElements()) {
                ZipEntry entry = entries.nextElement();
                entryCount++;

                // 条目数检查
                if (entryCount > MAX_ENTRY_COUNT) {
                    log.error("The number of ZIP entries exceeds the limit. A maximum of {} entries are allowed.",
                            MAX_ENTRY_COUNT);
                    throw new AgentStudioException(StudioError.ZIP_FILE_COUNT_EXCEED_LIMIT);
                }

                // 嵌套ZIP检查
                if (entry.getName().toLowerCase(Locale.ROOT).endsWith(".zip")) {
                    log.error("ZIP files cannot be nested in other ZIP files: {}", entry.getName());
                    throw new AgentStudioException(StudioError.FILE_NESTED_ZIP);
                }

                // 路径深度检查
                int depth = calculatePathDepth(entry.getName());
                if (depth > MAX_DEPTH) {
                    log.error("The depth of the ZIP file path is too deep. The maximum number of allowed levels is {}." +
                            " Current path: {}", MAX_DEPTH, entry.getName());
                    throw new AgentStudioException(StudioError.ZIP_PATH_TOO_DEEP);
                }

                // 路径穿越检查
                if (containsPathTraversal(entry.getName())) {
                    log.error("The ZIP file contains a path traversal vulnerability, an insecure path: {}", entry.getName());
                    throw new AgentStudioException(StudioError.INSECURE_PATH);
                }

                totalSize += entry.getSize();
                pathDepthMap.put(entry.getName(), depth);

            }

            // 解压后总大小检查
            if (totalSize > MAX_EXTRACTED_SIZE) {
                log.error("The extracted size exceeds the limit, the maximum size is 100 MB: {}", formatFileSize(totalSize));
                throw new AgentStudioException(StudioError.SKILL_SIZE_EXCEED_LIMIT);
            }

            // 符号链接检查：依据中央目录中各条目的 Unix 模式（ZipEntry 不暴露 external attributes）
            validateNoSymbolicLink(zipFile);

        } catch (IOException e) {
            log.error("ZIP verification failed: {}", e.getMessage(), e);
            throw new AgentStudioException(StudioError.ILLEGAL_FILE);
        }
    }

    /**
     * 计算路径深度
     */
    private static int calculatePathDepth(String path) {
        if (path == null || path.isEmpty()) {
            return 0;
        }

        String normalizedPath = path.replace('\\', '/');
        String[] parts = normalizedPath.split("/");

        // 移除空字符串（连续分隔符或路径末尾的分隔符）
        int nonEmptyParts = 0;
        for (String part : parts) {
            if (!part.isEmpty()) {
                nonEmptyParts++;
            }
        }

        return nonEmptyParts;
    }

    /**
     * 检查路径穿越。
     *
     * <p>拦截以下三类恶意条目名：</p>
     * <ol>
     *   <li>相对路径穿越：包含 {@code ../} 或 {@code ..\}，或以 {@code ..} 开头；</li>
     *   <li>绝对路径条目：以 {@code /} 或 {@code \} 开头，或以 Windows 盘符（如 {@code C:}）开头，
     *       避免 {@code destDir.resolve(entry.getName())} 写出到临时目录之外；</li>
     *   <li>盘符分隔：包含 {@code :} 作为路径段（Windows 盘符）。</li>
     * </ol>
     */
    private static boolean containsPathTraversal(String path) {
        if (path == null || path.isEmpty()) {
            return false;
        }
        if (path.contains("../") || path.contains("..\\") || path.startsWith("..")) {
            return true;
        }
        // 绝对路径条目（Unix 或 Windows）
        if (path.charAt(0) == '/' || path.charAt(0) == '\\') {
            return true;
        }
        // Windows 盘符绝对路径，如 C:\ 或 C:/（长度 >= 2 且第 2 个字符为 ':'）
        if (path.length() >= 2 && path.charAt(1) == ':') {
            return true;
        }
        return false;
    }

    /**
     * 校验 ZIP 中不含符号链接：解析中央目录，逐条检查 external attributes 高 16 位中的 Unix 文件类型位。
     *
     * <p>仅依据条目属性判断，不再按文件名关键字（.lnk / .url / desktop.ini / ._* / .link / .symlink）推断：
     * external attributes 高 16 位为 Unix 模式（文件类型位 + 权限位），文件类型位等于 S_IFLNK（0120000）即为符号链接。
     * 无论 zip 由哪个平台生成，Windows 生成的条目该字段通常为 0，不会误判；
     * macOS 打包产生的 {@code ._xxx} AppleDouble 文件是普通文件（S_IFREG），同样不会误判。</p>
     *
     * <p>JDK 的 {@link ZipEntry} 不暴露 external attributes，因此按 ZIP 规范直接解析中央目录。
     * 调用前文件已通过 {@link #validateFileSize}（不超过 {@link #MAX_ZIP_SIZE}），可整体读入内存。</p>
     *
     * @throws IOException 中央目录结构不符合 ZIP 规范时抛出，由调用方按 ILLEGAL_FILE 拒绝（失败关闭）
     */
    private static void validateNoSymbolicLink(File zipFile) throws IOException {
        ByteBuffer buffer = ByteBuffer.wrap(Files.readAllBytes(zipFile.toPath())).order(ByteOrder.LITTLE_ENDIAN);

        int endOfCentralDir = findEndOfCentralDirectory(buffer);
        if (endOfCentralDir < 0) {
            throw new ZipException("End of central directory record not found");
        }
        int entryCount = Short.toUnsignedInt(buffer.getShort(endOfCentralDir + END_OF_CENTRAL_DIR_OFFSET_ENTRY_COUNT));
        long centralDirSize = Integer.toUnsignedLong(buffer.getInt(endOfCentralDir + END_OF_CENTRAL_DIR_OFFSET_CEN_SIZE));
        long centralDirOffset = Integer.toUnsignedLong(buffer.getInt(endOfCentralDir + END_OF_CENTRAL_DIR_OFFSET_CEN_OFFSET));

        // ZIP64：经典 EOCD 中对应字段以 0xFFFF / 0xFFFFFFFF 占位，真实值位于其前方的 Zip64 EOCD 记录。
        // 中央目录之后依次是 Zip64 EOCD（56 字节）和 locator（20 字节），再才是经典 EOCD，
        // 因此中央目录结束于 Zip64 EOCD 起始，不能按经典 EOCD 回退定位。
        int centralDirectoryEnd = endOfCentralDir;
        if (entryCount == 0xFFFF || centralDirSize == 0xFFFFFFFFL || centralDirOffset == 0xFFFFFFFFL) {
            int zip64End = endOfCentralDir - ZIP64_END_OF_CENTRAL_DIR_LOCATOR_LENGTH
                    - ZIP64_END_OF_CENTRAL_DIR_FIXED_LENGTH;
            if (zip64End < 0 || Integer.toUnsignedLong(buffer.getInt(zip64End)) != ZIP64_END_OF_CENTRAL_DIR_SIGNATURE) {
                throw new ZipException("Zip64 end of central directory record not found");
            }
            long zip64EntryCount = buffer.getLong(zip64End + ZIP64_END_OF_CENTRAL_DIR_OFFSET_ENTRY_COUNT);
            if (zip64EntryCount < 0 || zip64EntryCount > MAX_ENTRY_COUNT) {
                throw new ZipException("Invalid zip64 entry count: " + zip64EntryCount);
            }
            entryCount = (int) zip64EntryCount;
            centralDirSize = buffer.getLong(zip64End + ZIP64_END_OF_CENTRAL_DIR_OFFSET_CEN_SIZE);
            centralDirOffset = buffer.getLong(zip64End + ZIP64_END_OF_CENTRAL_DIR_OFFSET_CEN_OFFSET);
            centralDirectoryEnd = zip64End;
        }

        // 常规情况直接使用记录的偏移；若 zip 前带有附加数据（如自解压头）导致记录的偏移不正确，按中央目录结束位置回退
        int pos = (int) centralDirOffset;
        if (pos + centralDirSize != centralDirectoryEnd) {
            pos = centralDirectoryEnd - (int) centralDirSize;
        }
        if (pos < 0) {
            throw new ZipException("Invalid central directory offset: " + centralDirOffset);
        }

        for (int i = 0; i < entryCount; i++) {
            if (pos + CENTRAL_DIR_HEADER_FIXED_LENGTH > centralDirectoryEnd
                    || Integer.toUnsignedLong(buffer.getInt(pos)) != CENTRAL_DIR_HEADER_SIGNATURE) {
                throw new ZipException("Invalid central directory header at offset " + pos);
            }
            long externalAttributes = Integer.toUnsignedLong(buffer.getInt(pos + CEN_OFFSET_EXTERNAL_ATTRIBUTES));
            if (isSymbolicLink(externalAttributes)) {
                log.error("The ZIP file contains symbolic links, unsafe paths: {}",
                        decodeEntryName(buffer, pos + CENTRAL_DIR_HEADER_FIXED_LENGTH,
                                Short.toUnsignedInt(buffer.getShort(pos + CEN_OFFSET_NAME_LENGTH))));
                throw new AgentStudioException(StudioError.UNSAFE_PATH);
            }
            pos += CENTRAL_DIR_HEADER_FIXED_LENGTH
                    + Short.toUnsignedInt(buffer.getShort(pos + CEN_OFFSET_NAME_LENGTH))
                    + Short.toUnsignedInt(buffer.getShort(pos + CEN_OFFSET_EXTRA_LENGTH))
                    + Short.toUnsignedInt(buffer.getShort(pos + CEN_OFFSET_COMMENT_LENGTH));
        }
    }

    /**
     * 从文件尾部向前查找 End of Central Directory 记录（签名 0x06054b50），允许其后存在最长 64KB 的注释；未找到返回 -1。
     *
     * <p>合法 EOCD 必须恰好结束于文件末尾（pos + 22 + commentLength == 文件长度）：按 ZIP 规范，EOCD 之后的归档注释是文件中
     * 最后一段数据，JDK {@link ZipFile} 定位 EOCD 时同样优先取结束于文件末尾的那条。若只要求 {@code <=}，攻击者可在真实 EOCD
     * 的注释里嵌入一个带较小 commentLength 的伪造 EOCD，反向扫描会先命中它，随后按攻击者控制的中央目录解析，漏掉真实符号链接
     * 条目；因此不满足该条件的签名一律视为注释内容跳过。EOCD 之后另有额外数据的包（规范外）由此按 ILLEGAL_FILE 拒绝（失败关闭）。</p>
     */
    private static int findEndOfCentralDirectory(ByteBuffer buffer) {
        int lastPos = buffer.limit() - END_OF_CENTRAL_DIR_MIN_LENGTH;
        int firstPos = Math.max(0, lastPos - END_OF_CENTRAL_DIR_MAX_COMMENT_LENGTH);
        for (int pos = lastPos; pos >= firstPos; pos--) {
            if (Integer.toUnsignedLong(buffer.getInt(pos)) == END_OF_CENTRAL_DIR_SIGNATURE) {
                int commentLength = Short.toUnsignedInt(buffer.getShort(pos + END_OF_CENTRAL_DIR_OFFSET_COMMENT_LENGTH));
                if (pos + END_OF_CENTRAL_DIR_MIN_LENGTH + commentLength == buffer.limit()) {
                    return pos;
                }
            }
        }
        return -1;
    }

    /**
     * 解码中央目录条目名（仅用于日志）
     */
    private static String decodeEntryName(ByteBuffer buffer, int offset, int length) {
        if (offset < 0 || length < 0 || offset + length > buffer.limit()) {
            return "<unknown>";
        }
        byte[] name = new byte[length];
        buffer.duplicate().position(offset).get(name);
        return new String(name, StandardCharsets.UTF_8);
    }

    /**
     * 检查 external attributes 高 16 位的 Unix 文件类型位是否为符号链接（S_IFLNK）
     */
    private static boolean isSymbolicLink(long externalAttributes) {
        int unixMode = (int) ((externalAttributes >>> 16) & 0xFFFF);
        return (unixMode & UNIX_FILE_TYPE_MASK) == UNIX_SYMLINK_FILE_TYPE;
    }

    /**
     * 验证解压后的内容。
     *
     * <p>解压到临时目录的根级（不再拼接 zipFileName 子层），使平铺包的 SKILL.md 真正位于根级，
     * 单文件夹包的 {name}/SKILL.md 也位于根级下。tempDir 即为 extractionRoot，
     * 由 {@link #validateDirectoryStructure(Path)} 递归定位 SKILL.md（根级优先）。</p>
     *
     * @return 从 SKILL.md 解析得到的 frontmatter
     */
    private static Map<String, Object> validateExtractedContent(File zipFile) {
        Path tempDir = null;
        try {
            // 直接在 tempDir 根解压，不再创建 zipFileName 子目录
            tempDir = Files.createTempDirectory("skill-validate");
            unzip(zipFile, tempDir);

            // 验证目录结构并定位 SKILL.md
            Path skillMdFile = validateDirectoryStructure(tempDir);

            // 验证SKILL.md文件并返回 frontmatter
            return validateSkillMdFile(skillMdFile);

        } catch (IOException e) {
            log.error("Failed to verify the decompressed content: {}", e.getMessage(), e);
            throw new AgentStudioException(StudioError.RESOURCE_READER_ERROR);
        } finally {
            if (tempDir != null) {
                deleteDirectoryQuietly(tempDir);
            }
        }
    }

    /**
     * 解压ZIP文件
     */
    private static void unzip(File zipFile, Path destDir) throws IOException {
        try (ZipFile zip = openZipFile(zipFile)) {
            Enumeration<? extends ZipEntry> entries = zip.entries();

            while (entries.hasMoreElements()) {
                ZipEntry entry = entries.nextElement();

                if (entry.isDirectory()) {
                    continue;
                }

                Path destPath = destDir.resolve(entry.getName());

                // 确保父目录存在
                Files.createDirectories(destPath.getParent());

                // 解压文件
                try (InputStream is = zip.getInputStream(entry);
                     OutputStream os = Files.newOutputStream(destPath)) {
                    byte[] buffer = new byte[1024];
                    int len;
                    while ((len = is.read(buffer)) > 0) {
                        os.write(buffer, 0, len);
                    }
                }
            }
        }
    }

    /**
     * 验证目录结构并定位 SKILL.md。
     *
     * <p>结构限制对齐 Claude Agent Skills 规范：只需存在 SKILL.md 且 frontmatter 必填 name、description。
     * 不再要求 SKILL.md 位于平铺根级或唯一的直接子目录根级，不再比对目录名与 name，
     * 也不再限制根级额外文件/目录的数量（如 {@code assets/ + my-skill/SKILL.md}、{@code a/b/SKILL.md} 均合法）。
     * macOS 打包元数据（{@code __MACOSX/}、{@code .DS_Store}、{@code ._*}）不参与结构判定。</p>
     *
     * <p>定位规则：</p>
     * <ol>
     *   <li>优先根级 SKILL.md（文件名大小写不敏感）：
     *     <ul>
     *       <li>根级带 frontmatter → 直接选用；但子目录不能再出现带 frontmatter 的 SKILL.md，
     *           否则无法确定 skill 入口，按歧义拒绝；</li>
     *       <li>根级不带 frontmatter 且子目录也没有带 frontmatter 的 SKILL.md → 仍选根级，
     *           交给 validateFrontmatter 报 NAME_FIELD_MISSING 等精确错误码；</li>
     *       <li>根级不带 frontmatter 而子目录有带 frontmatter 的 → 根级视为普通文档，回落到第 2 步；</li>
     *     </ul>
     *   </li>
     *   <li>在全部候选中取带 frontmatter 的、路径最浅的唯一 SKILL.md；最浅层有多份带 frontmatter 的
     *       （如 {@code dir1/SKILL.md} 与 {@code dir2/SKILL.md}）→ 歧义拒绝。
     *       若全部候选都不带 frontmatter，则在全部候选中按同样规则选取，
     *       交给 validateFrontmatter 报精确错误码（SKILL.md 缺字段时仍能定位到文件）。</li>
     * </ol>
     *
     * @param baseDir 解压根目录（即 tempDir）
     * @return 定位到的 SKILL.md 文件路径
     * @throws AgentStudioException 不存在任何 SKILL.md 或存在歧义时抛出 FILES_NUMBER_DOES_NOT_MATCH
     */
    private static Path validateDirectoryStructure(Path baseDir) throws IOException {
        // 收集全部 SKILL.md 候选（跳过 macOS 元数据），按（深度, 路径）升序：根级最前，同层按路径字典序稳定排序
        List<Path> candidates = new ArrayList<>();
        try (Stream<Path> paths = Files.walk(baseDir)) {
            paths.filter(Files::isRegularFile)
                    .filter(p -> p.getFileName() != null
                            && SKILL_MD_FILE_NAME.equalsIgnoreCase(p.getFileName().toString()))
                    .filter(p -> !isMacOsMetadata(baseDir.relativize(p)))
                    .sorted(Comparator.comparingInt((Path p) -> relativeDepth(baseDir, p))
                            .thenComparing(Path::toString))
                    .forEach(candidates::add);
        }

        if (candidates.isEmpty()) {
            log.error("Directory check failed - no SKILL.md found under: {}", baseDir);
            throw new AgentStudioException(StudioError.FILES_NUMBER_DOES_NOT_MATCH);
        }

        // 情况1：根级 SKILL.md 优先（平铺结构），允许任意数量的附属文件/目录
        Path rootSkillMd = relativeDepth(baseDir, candidates.get(0)) == 1 ? candidates.get(0) : null;
        if (rootSkillMd != null) {
            boolean rootHasFrontmatter = isSkillMdWithFrontmatter(rootSkillMd);
            long childWithFrontmatter = candidates.stream()
                    .skip(1)
                    .filter(ZipValidationUtils::isSkillMdWithFrontmatter)
                    .count();
            if (rootHasFrontmatter) {
                // 根级带 frontmatter：不允许子目录再出现带 frontmatter 的 SKILL.md（歧义）
                if (childWithFrontmatter > 0) {
                    log.error("Multiple SKILL.md with frontmatter detected: root + {} child", childWithFrontmatter);
                    throw new AgentStudioException(StudioError.FILES_NUMBER_DOES_NOT_MATCH);
                }
                return rootSkillMd; // 有效结构（平铺）
            } else if (childWithFrontmatter == 0) {
                // 根级不带 frontmatter，子目录也没有带 frontmatter 的 SKILL.md
                // 仍按平铺处理，交给 validateFrontmatter 报 NAME_FIELD_MISSING 等精确错误码
                return rootSkillMd;
            }
            // 根级不带 frontmatter 但子目录有带 frontmatter 的 → 根级是普通文档，回落到情况2
        }

        // 情况2：递归定位——优先用带 frontmatter 的候选消歧；若全部不带 frontmatter，用全部候选
        List<Path> frontmatterCandidates = candidates.stream()
                .filter(ZipValidationUtils::isSkillMdWithFrontmatter)
                .toList();
        List<Path> pool = frontmatterCandidates.isEmpty() ? candidates : frontmatterCandidates;

        // pool 继承 candidates 的升序，第一个即最浅；最浅层必须唯一
        int shallowestDepth = relativeDepth(baseDir, pool.get(0));
        List<Path> shallowest = pool.stream()
                .filter(p -> relativeDepth(baseDir, p) == shallowestDepth)
                .toList();
        if (shallowest.size() != 1) {
            log.error("Directory check failed - ambiguous SKILL.md at depth {}: {}",
                    shallowestDepth, shallowest);
            throw new AgentStudioException(StudioError.FILES_NUMBER_DOES_NOT_MATCH);
        }

        return shallowest.get(0); // 有效结构
    }

    /**
     * 相对解压根目录的路径段数：根级文件为 1，{@code a/SKILL.md} 为 2，{@code a/b/SKILL.md} 为 3
     */
    private static int relativeDepth(Path baseDir, Path path) {
        return baseDir.relativize(path).getNameCount();
    }

    /**
     * 是否为 macOS 打包元数据：{@code __MACOSX/} 资源分叉目录、AppleDouble {@code ._*} 文件、{@code .DS_Store}
     */
    private static boolean isMacOsMetadata(Path relativePath) {
        for (Path segment : relativePath) {
            String name = segment.toString();
            if (name.equalsIgnoreCase(MACOSX_RESOURCE_FORK_DIR)
                    || name.startsWith(MACOSX_APPLE_DOUBLE_PREFIX)
                    || name.equalsIgnoreCase(MACOSX_FINDER_INFO_FILE)) {
                return true;
            }
        }
        return false;
    }

    /**
     * 验证SKILL.md文件，并返回解析得到的 frontmatter。
     *
     * <p>SKILL.md 的定位由 {@link #validateDirectoryStructure(Path)} 完成（根级优先，否则取带 frontmatter 的最浅一份），
     * 本方法只负责读取指定文件、解析 frontmatter 并校验必填字段。</p>
     *
     * @param skillMdFile 已定位到的 SKILL.md 文件
     * @return 解析得到的 frontmatter
     */
    private static Map<String, Object> validateSkillMdFile(Path skillMdFile) throws IOException {
        // 读取文件内容
        String content = Files.readString(skillMdFile);

        // 解析YAML
        Map<String, Object> frontmatterYaml = parseYamlFrontmatter(content);

        // 验证frontmatter字段
        validateFrontmatter(frontmatterYaml);

        return frontmatterYaml;
    }

    /**
     * 判断文件是否为带 YAML frontmatter（含 name 和 description 字段）的有效 SKILL.md。
     *
     * <p>用于区分真正的 skill 定义文件与碰巧命名为 SKILL.md 的普通文档。
     * 多模块聚合包（如 ima-skills）的子目录中可能存在同名的普通 md 文档，
     * 它们没有 frontmatter，不应被当作 skill 入口参与结构判定。
     * 与前端 parseSkillMd 判据对齐：同时检查 name 和 description 非空。</p>
     */
    private static boolean isSkillMdWithFrontmatter(Path skillMdPath) {
        try {
            String content = Files.readString(skillMdPath);
            Map<String, Object> fm = parseYamlFrontmatter(content);
            Object name = fm.get(FIELD_NAME);
            Object description = fm.get(FIELD_DESCRIPTION);
            return name != null && !name.toString().trim().isEmpty()
                    && description != null && !description.toString().trim().isEmpty();
        } catch (IOException e) {
            log.warn("Failed to read SKILL.md for frontmatter check: {}", skillMdPath);
            return false;
        }
    }

    /**
     * 解析YAML frontmatter。
     *
     * <p>本方法仅返回解析结果，不再写入静态变量，避免并发导入时的线程安全问题。
     * 历史问题：原实现同时写入 ZipValidationUtils.frontmatter 静态变量，
     * 在多线程并发导入时会互相覆盖，导致 frontmatter 数据不一致。</p>
     *
     * <p>使用 SnakeYAML 的 {@link SafeConstructor} 解析（仅允许基础类型，禁止任意反序列化 tag），
     * 以正确支持列表、嵌套对象等写法：如 {@code allowed-tools:} 下的 {@code - https://...} 列表项、
     * {@code metadata:} 下的嵌套字段，不会再因行内冒号被误当成字段名。解析后 name/description/compatibility
     * 统一转为字符串（非字符串类型按 toString 处理，空值仍算缺失）。</p>
     *
     * <p>若 frontmatter 不是严格合法的 YAML（如未加引号的普通字符串中含 {@code ": "}、使用 Tab 缩进），
     * 则回退到逐行解析，只保证顶层 {@code key: value} 与 block scalar 可用，避免格式放宽后反而新增拒绝。</p>
     *
     * @param content SKILL.md 文件内容
     * @return 解析得到的 frontmatter（无 frontmatter 时为空 Map）
     */
    private static Map<String, Object> parseYamlFrontmatter(String content) {
        String frontmatterText = extractFrontmatterText(content);
        if (frontmatterText == null) {
            return new LinkedHashMap<>();
        }

        Map<String, Object> result = new LinkedHashMap<>();
        Object loaded;
        try {
            loaded = newFrontmatterYaml().load(frontmatterText);
        } catch (RuntimeException e) {
            // YAMLException 等运行时异常：frontmatter 不是严格合法的 YAML，回退到逐行解析
            log.warn("Failed to parse YAML frontmatter, fall back to line-based parsing: {}", e.getMessage());
            return parseFrontmatterByLines(frontmatterText);
        }
        if (loaded instanceof Map) {
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) loaded).entrySet()) {
                result.put(String.valueOf(entry.getKey()), entry.getValue());
            }
        }
        normalizeTextField(result, FIELD_NAME);
        normalizeTextField(result, FIELD_DESCRIPTION);
        normalizeTextField(result, FIELD_COMPATIBILITY);
        return result;
    }

    /**
     * 创建 frontmatter 解析器：SafeConstructor 仅允许基础类型，禁止任意反序列化 tag。
     *
     * <p>Yaml 实例非线程安全，每次调用新建（无状态、开销很小）；重复 key 不视为错误（后者覆盖前者），
     * 与原逐行解析的行为一致。</p>
     */
    private static Yaml newFrontmatterYaml() {
        LoaderOptions loaderOptions = new LoaderOptions();
        loaderOptions.setAllowDuplicateKeys(true);
        return new Yaml(new SafeConstructor(loaderOptions));
    }

    /**
     * 提取 frontmatter 文本：起始 --- 在文件开头，结束 --- 必须在行首（前面是换行符），
     * 避免匹配 block scalar 内容中的缩进 ---。无 frontmatter 时返回 null。
     */
    private static String extractFrontmatterText(String content) {
        if (!content.startsWith("---")) {
            return null;
        }
        int endFront = -1;
        int searchFrom = 3;
        while (true) {
            int pos = content.indexOf("---", searchFrom);
            if (pos == -1) {
                break;
            }
            // 必须在行首：pos==0（不可能，前面有起始---）或前一个字符是换行
            if (pos > 0 && content.charAt(pos - 1) == '\n') {
                endFront = pos;
                break;
            }
            searchFrom = pos + 3;
        }
        return endFront == -1 ? null : content.substring(3, endFront).trim();
    }

    /**
     * 将 name/description/compatibility 统一转为去除首尾空白的字符串（null 保持缺失）。
     * 非 String 类型（如数字、布尔、列表）按 toString 处理。
     */
    private static void normalizeTextField(Map<String, Object> frontmatter, String key) {
        Object value = frontmatter.get(key);
        if (value != null) {
            frontmatter.put(key, String.valueOf(value).trim());
        }
    }

    /**
     * 逐行解析 frontmatter（SnakeYAML 解析失败时的回退方案）。
     *
     * <p>只解析顶层 {@code key: value}，跳过缩进行（列表项/嵌套字段）与注释行；
     * 支持 {@code |} / {@code >} block scalar（含 chomping indicator），兼容 CRLF 换行。</p>
     */
    private static Map<String, Object> parseFrontmatterByLines(String frontmatterText) {
        Map<String, Object> result = new LinkedHashMap<>();

        String[] lines = frontmatterText.split("\n");
        int idx = 0;
        while (idx < lines.length) {
            String rawLine = lines[idx];
            if (!rawLine.isEmpty() && (rawLine.charAt(0) == ' ' || rawLine.charAt(0) == '\t')) {
                idx++;
                continue;
            }

            String line = rawLine.trim();
            if (line.isEmpty() || line.startsWith("#")) {
                idx++;
                continue;
            }

            int colonIndex = line.indexOf(':');
            if (colonIndex > 0) {
                String key = line.substring(0, colonIndex).trim();
                String value = line.substring(colonIndex + 1).trim();

                // YAML block scalar: | (literal) 或 > (folded)，支持 chomping indicator (- +)
                // 如 |- (strip)、|+ (keep)、>- (strip)、>+ (keep)
                boolean isBlockScalar = value.equals("|") || value.equals(">")
                        || value.equals("|-") || value.equals("|+")
                        || value.equals(">-") || value.equals(">+");
                if (isBlockScalar) {
                    boolean isFolded = value.startsWith(">");
                    // chomping indicator (- +) 对 description 用途无实质影响（末尾 trim）
                    StringBuilder blockValue = new StringBuilder();
                    idx++;
                    boolean firstLine = true;
                    boolean lastWasBlankLine = false;
                    while (idx < lines.length) {
                        String bl = lines[idx];
                        // 去除行尾 \r 以兼容 Windows CRLF 换行
                        String blTrimmed = bl.replace("\r", "");
                        // 空行属于 block 内容（段落分隔）
                        if (blTrimmed.isEmpty()) {
                            idx++;
                            if (blockValue.length() > 0) {
                                blockValue.append("\n");
                            }
                            lastWasBlankLine = true;
                            continue;
                        }
                        // 缩进行属于 block scalar
                        if (bl.charAt(0) == ' ' || bl.charAt(0) == '\t') {
                            if (!firstLine && !lastWasBlankLine) {
                                // folded 模式换行合并为空格，但空行后不再追加空格（YAML folded 语义）
                                blockValue.append(isFolded ? " " : "\n");
                            }
                            blockValue.append(bl.trim());
                            firstLine = false;
                            lastWasBlankLine = false;
                            idx++;
                        } else {
                            // 非缩进行且非空行 → block 结束
                            break;
                        }
                    }
                    value = blockValue.toString().trim();
                    result.put(key, value);
                    continue;
                }

                // 处理布尔值
                if ("true".equalsIgnoreCase(value)) {
                    value = "true";
                } else if ("false".equalsIgnoreCase(value)) {
                    value = "false";
                }

                result.put(key, value);
            }
            idx++;
        }

        normalizeTextField(result, FIELD_NAME);
        normalizeTextField(result, FIELD_DESCRIPTION);
        normalizeTextField(result, FIELD_COMPATIBILITY);
        return result;
    }

    /**
     * 验证frontmatter字段。
     *
     * <p>只校验必填的 name、description（非空 + 现有长度/格式），以及 compatibility 的长度上限；
     * 其余字段忽略。不再比对 SKILL.md 所在目录名与 name 是否一致。</p>
     *
     * @param frontmatterYaml 从 SKILL.md 解析得到的 frontmatter
     */
    private static void validateFrontmatter(Map<String, Object> frontmatterYaml) {

        // 检查必填字段
        Object name = frontmatterYaml.get(FIELD_NAME);
        if (name == null || name.toString().trim().isEmpty()) {
            log.error("The name cannot be empty.");
            throw new AgentStudioException(StudioError.NAME_FIELD_MISSING);
        } else {
            validateName(name.toString());
        }

        Object description = frontmatterYaml.get(FIELD_DESCRIPTION);
        if (description == null || description.toString().trim().isEmpty()) {
            log.error("The description cannot be empty.");
            throw new AgentStudioException(StudioError.DESCRIPTION_FIELD_MISSING);
        } else {
            validateDescription(description.toString());
        }

        // 检查compatibility字段
        Object compatibility = frontmatterYaml.get(FIELD_COMPATIBILITY);
        if (compatibility != null) {
            validateCompatibility(compatibility.toString());
        }
    }

    /**
     * 验证name字段
     */
    private static void validateName(String name) {
        if (name.isEmpty() || name.length() > 64) {
            log.error("The length must be between 1 and 64 characters.");
            throw new AgentStudioException(StudioError.NAME_FORMAT_MISMATCH);
        }

        if (!NAME_PATTERN.matcher(name).matches()) {
            log.error("The name field does not meet the specifications.");
            throw new AgentStudioException(StudioError.NAME_FORMAT_MISMATCH);
        }
    }

    /**
     * 验证description字段
     */
    private static void validateDescription(String description) {
        if (description.isEmpty() || description.length() > 1024) {
            log.error("The length must be between 1 and 1024 characters.");
            throw new AgentStudioException(StudioError.DESCRIPTION_LENGTH_EXCEED);
        }

        if (!DESCRIPTION_PATTERN.matcher(description).matches()) {
            log.error("Cannot contain XML tags");
            throw new AgentStudioException(StudioError.INVALID_CHARACTER);
        }
    }

    /**
     * 验证compatibility字段
     */
    private static void validateCompatibility(String compatibility) {
        if (compatibility.length() > 500) {
            log.error("The length must be between 1 and 500 characters.");
            throw new AgentStudioException(StudioError.COMPATIBILITY_LENGTH_EXCEED);
        }
    }

    /**
     * 删除目录
     */
    private static void deleteDirectoryQuietly(Path path) {
        try {
            try (Stream<Path> paths = Files.walk(path)) {
                paths.sorted(Comparator.reverseOrder())
                        .forEach(p -> {
                            try {
                                Files.deleteIfExists(p);
                            } catch (IOException e) {
                                log.warn("The file cannot be deleted: {}", p, e);
                            }
                        });
            }
        } catch (IOException e) {
            log.warn("The directory cannot be deleted: {}", path, e);
        }
    }

    /**
     * 格式化文件大小
     */
    private static String formatFileSize(long size) {
        if (size < 1024) {
            return size + " B";
        } else if (size < 1024 * 1024) {
            return String.format("%.1f KB", size / 1024.0);
        } else {
            return String.format("%.1f MB", size / (1024.0 * 1024.0));
        }
    }

    private static boolean isValidZipHeader(byte[] header, int bytesRead) {
        if (bytesRead != 4) {
            return false;
        }
        return header[0] == 0x50 && header[1] == 0x4B && header[2] == 0x03 && header[3] == 0x04;
    }

    /**
     * 如果是平铺结构（根级有 SKILL.md），重打包为 {name}/ 结构。
     * 单文件夹结构则原样返回入参 zipFile。
     *
     * <p><b>安全约定</b>：本方法内部调用 {@link #unzip(File, Path)} 解压入参 zip，
     * 不再做路径穿越/符号链接/条目数等安全校验。调用方<b>必须</b>先调用
     * {@link #validateZipFile(File)} 完成安全校验后再调用本方法，
     * 否则可能解压恶意构造的 zip 导致路径穿越风险。</p>
     *
     * <p><b>并发安全</b>：重打包产物使用 {@link Files#createTempFile(String, String, File[])}
     * 生成 UUID 前缀的唯一临时文件（与 {@code convertToZipFile} 命名策略一致），
     * 避免多线程并发导入同名 skill 时写同一路径导致互相覆盖或被 finally 误删。
     * 调用方 finally 仅负责清理本方法返回的 zip 文件（若与入参不同），不会误删他人产物。</p>
     *
     * <p><b>边缘场景</b>：若平铺包根级恰好存在与 skillName 同名的子目录
     * （如 SKILL.md + my-skill/helper.py，其中 name=my-skill），
     * {@code Files.createDirectories} 不会报错（目录已存在），
     * {@code Files.list} 循环对该同名目录的 {@code !entry.equals(targetDir)} 为 false → 跳过移动，
     * 该目录原内容保留在 tempDir/my-skill/ 下；后续 zipDirectory(tempDir/my-skill, ...)
     * 会把原内容一并打包。最终结果正确（my-skill/SKILL.md + my-skill/helper.py）。
     * 但若根级存在与 skillName 同名的<b>文件</b>（非目录），{@code Files.createDirectories}
     * 会抛 {@link java.nio.file.FileAlreadyExistsException} → 被泛化为 RESOURCE_READER_ERROR，
     * 本实现显式捕获并返回更精确的 NAME_FORMAT_MISMATCH。</p>
     *
     * @param zipFile 已通过 {@link #validateZipFile(File)} 校验的 zip 文件
     * @param skillName SKILL.md frontmatter 中的 name 字段值
     * @return 重打包后的 zip（平铺结构）或原入参（单文件夹结构）
     */
    public static File repackIfFlat(File zipFile, String skillName) {
        Path tempDir = null;
        File repackedZip = null;  // 提前声明，便于 catch/finally 引用
        try {
            tempDir = Files.createTempDirectory("skill-repack");
            // 复用现有 private unzip（同类内可直接调用）
            unzip(zipFile, tempDir);

            Path rootSkillMd = tempDir.resolve("SKILL.md");
            if (!Files.exists(rootSkillMd) || !isSkillMdWithFrontmatter(rootSkillMd)) {
                // 单文件夹结构，或根级 SKILL.md 不带 frontmatter（非平铺 skill 入口），无需重打包
                return zipFile;
            }

            // 平铺结构：创建 {skillName}/ 子目录，将根级所有条目移入
            Path targetDir = tempDir.resolve(skillName);
            try {
                Files.createDirectories(targetDir);
            } catch (java.nio.file.FileAlreadyExistsException faee) {
                // 根级已存在与 skillName 同名的文件（非目录），结构非法
                log.error("Root-level entry conflicts with skill name directory: {}", skillName);
                throw new AgentStudioException(StudioError.NAME_FORMAT_MISMATCH);
            }
            try (Stream<Path> entries = Files.list(tempDir)) {
                for (Path entry : entries.toList()) {
                    if (!entry.equals(targetDir)) {
                        Path dest = targetDir.resolve(entry.getFileName());
                        Files.move(entry, dest, StandardCopyOption.REPLACE_EXISTING);
                    }
                }
            }

            // 重新打包为 zip：使用唯一临时文件，避免并发导入同名 skill 时互相覆盖
            // Files.createTempFile 要求 prefix 长度 >= 3，NAME_PATTERN 允许单字符 name（如 "a"），
            // 因此对 prefix 补足到至少 3 字符，避免 IllegalArgumentException 冒泡为未受控 500。
            String tempPrefix = skillName + "-";
            if (tempPrefix.length() < 3) {
                tempPrefix = "skill-" + tempPrefix;
            }
            repackedZip = Files.createTempFile(tempPrefix, ".zip").toFile();
            zipDirectory(targetDir, repackedZip, skillName);
            log.info("Repacked flat skill package to {}/ structure: {}", skillName, repackedZip.getName());
            return repackedZip;
        } catch (IOException e) {
            // 异常路径清理半成品 repackedZip，避免磁盘泄漏
            if (repackedZip != null && repackedZip.exists()) {
                if (!repackedZip.delete()) {
                    repackedZip.deleteOnExit();
                    log.warn("Failed to delete partial repacked zip: {}", repackedZip.getAbsolutePath());
                }
            }
            log.error("Failed to repack flat skill: {}", e.getMessage(), e);
            throw new AgentStudioException(StudioError.RESOURCE_READER_ERROR);
        } catch (IllegalArgumentException e) {
            // 兜底：即使 prefix 规则变化导致 IllegalArgumentException，也转为受控错误码
            log.error("Invalid temp file prefix for skillName: {}", skillName, e);
            throw new AgentStudioException(StudioError.RESOURCE_READER_ERROR);
        } finally {
            if (tempDir != null) {
                deleteDirectoryQuietly(tempDir);  // 复用现有 private 方法
            }
        }
    }

    /**
     * 将 dir 内所有内容打包为 zip，条目名为相对 dir 的相对路径，根目录名为 rootEntryName。
     *
     * <p>注意：不保留空目录条目（原平铺包中的空 __pycache__/ 等会在重打包后丢失，
     * 对 skill 运行时无影响，因 unzip 解压时根据文件父目录会自动重建非空目录）。</p>
     */
    private static void zipDirectory(Path dir, File outputZip, String rootEntryName) throws IOException {
        try (FileOutputStream fos = new FileOutputStream(outputZip);
             ZipOutputStream zos = new ZipOutputStream(fos, StandardCharsets.UTF_8)) {
            try (Stream<Path> stream = Files.walk(dir)) {
                List<Path> files = stream.filter(Files::isRegularFile).toList();
                for (Path file : files) {
                    String relative = rootEntryName + "/" + dir.relativize(file).toString()
                            .replace('\\', '/');
                    ZipEntry entry = new ZipEntry(relative);
                    zos.putNextEntry(entry);
                    Files.copy(file, zos);
                    zos.closeEntry();
                }
            }
        }
    }

}
