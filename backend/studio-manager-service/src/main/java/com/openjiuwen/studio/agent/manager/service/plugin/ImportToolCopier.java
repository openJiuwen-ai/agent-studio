/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.plugin;

import com.openjiuwen.studio.agent.manager.entity.ToolEntity;

import org.mapstruct.Mapper;
import org.mapstruct.ReportingPolicy;
import org.mapstruct.control.DeepClone;
import org.mapstruct.factory.Mappers;

import java.util.Date;

@Mapper(mappingControl = DeepClone.class, unmappedTargetPolicy = ReportingPolicy.ERROR)
interface ImportToolCopier {
    ImportToolCopier INSTANCE = Mappers.getMapper(ImportToolCopier.class);

    ToolEntity copy(ToolEntity source);

    default Date copy(Date value) {
        return value == null ? null : (Date) value.clone();
    }
}
