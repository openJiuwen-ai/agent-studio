/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.openjiuwen.studio.agent.common.utils.SignatureUtils;

import lombok.extern.slf4j.Slf4j;

import org.springframework.web.multipart.MultipartFile;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.TimeUnit;

@Slf4j
final class ImportJsonLines implements AutoCloseable {
    private final BufferedReader reader;

    private final ObjectMapper mapper;

    private final String format;

    private final long bytes;

    private long readNanos;

    private long parseNanos;

    private long signatureNanos;

    private int lines;

    ImportJsonLines(MultipartFile file, ObjectMapper mapper, String format) throws IOException {
        long start = System.nanoTime();
        reader = new BufferedReader(new InputStreamReader(file.getInputStream(), StandardCharsets.UTF_8));
        readNanos = System.nanoTime() - start;
        this.mapper = mapper;
        this.format = format;
        bytes = file.getSize();
    }

    String readLine() throws IOException {
        long start = System.nanoTime();
        try {
            String line = reader.readLine();
            if (line != null) {
                lines++;
            }
            return line;
        } finally {
            readNanos += System.nanoTime() - start;
        }
    }

    <T> T parse(String line, Class<T> type) throws JsonProcessingException {
        long start = System.nanoTime();
        try {
            return mapper.readValue(line, type);
        } finally {
            parseNanos += System.nanoTime() - start;
        }
    }

    void verifySignature(SignatureUtils signatures, Object unsignedResource, String signature)
        throws JsonProcessingException {
        long start = System.nanoTime();
        try {
            signatures.verifySignature(mapper.writeValueAsString(unsignedResource), signature);
        } finally {
            signatureNanos += System.nanoTime() - start;
        }
    }

    @Override
    public void close() throws IOException {
        try {
            reader.close();
        } finally {
            log.info("Import JSONL file: format={}, bytes={}, lines={}, readMs={}, parseMs={}, signatureMs={}",
                format, bytes, lines, TimeUnit.NANOSECONDS.toMillis(readNanos),
                TimeUnit.NANOSECONDS.toMillis(parseNanos), TimeUnit.NANOSECONDS.toMillis(signatureNanos));
        }
    }
}
