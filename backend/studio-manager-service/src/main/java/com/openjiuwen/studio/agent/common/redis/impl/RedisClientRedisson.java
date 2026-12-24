/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
 */

package com.openjiuwen.studio.agent.common.redis.impl;

import com.openjiuwen.studio.agent.common.redis.RedisClient;
import com.openjiuwen.studio.agent.common.redis.RedisLock;
import com.openjiuwen.studio.agent.common.redis.config.RedisClientConfig;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.StreamReadConstraints;
import com.fasterxml.jackson.core.exc.StreamConstraintsException;
import com.fasterxml.jackson.databind.ObjectMapper;

import com.alibaba.fastjson2.JSON;

import io.netty.channel.ReflectiveChannelFactory;
import io.netty.resolver.dns.DefaultDnsCache;
import io.netty.resolver.dns.DefaultDnsCnameCache;
import io.netty.resolver.dns.DnsAddressResolverGroup;
import io.netty.resolver.dns.DnsNameResolverBuilder;
import lombok.extern.slf4j.Slf4j;

import org.apache.commons.lang3.StringUtils;
import org.redisson.Redisson;
import org.redisson.api.HostPortNatMapper;
import org.redisson.api.RAtomicLong;
import org.redisson.api.RBucket;
import org.redisson.api.RList;
import org.redisson.api.RLock;
import org.redisson.api.RScoredSortedSet;
import org.redisson.api.RedissonClient;
import org.redisson.api.options.CommonOptions;
import org.redisson.client.codec.Codec;
import org.redisson.client.codec.StringCodec;
import org.redisson.codec.JsonJacksonCodec;
import org.redisson.config.ClusterServersConfig;
import org.redisson.config.Config;
import org.redisson.config.ReadMode;
import org.redisson.config.SentinelServersConfig;
import org.redisson.config.SingleServerConfig;
import org.redisson.config.SubscriptionMode;

import java.time.Duration;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;

@Slf4j
public class RedisClientRedisson implements RedisClient {
    private static final String REDIS_PREFIX = "redis://";

    private static final String REDISSON_PREFIX = "redisson://";

    private static final String SYMBOL_CONCAT = ":";

    private static final String SYMBOL_SPLIT = ",";

    private final RedissonClient redissonClient;

    public RedisClientRedisson(RedisClientConfig redisClientConfig) {
        Config config = new Config();
        ObjectMapper objectMapper = new ObjectMapper();
        objectMapper.getFactory().setStreamReadConstraints(
            StreamReadConstraints.builder().maxStringLength(redisClientConfig.getJsonMaxStringLength()).build());
        config.setCodec(new JsonJacksonCodec(objectMapper));
        // 禁用 DNS 解析
        config.setAddressResolverGroupFactory((dataChannel, socketChannel, provider) -> {
            DnsNameResolverBuilder dnsResolverBuilder = new DnsNameResolverBuilder();
            dnsResolverBuilder.nameServerProvider(provider)
                .resolveCache(new DefaultDnsCache())
                .datagramChannelFactory(new ReflectiveChannelFactory<>(dataChannel))
                .cnameCache(new DefaultDnsCnameCache());
            dnsResolverBuilder.localAddress(null);
            return new DnsAddressResolverGroup(dnsResolverBuilder);
        });

        String mode = redisClientConfig.getRedisMode();
        log.info("Redis mode declared: {}", mode);
        if ("cluster".equalsIgnoreCase(mode)
            || (StringUtils.isBlank(mode) && StringUtils.isNotBlank(redisClientConfig.getClusterNodeList()))) {
            initClusterServer(config, redisClientConfig);
        } else if ("sentinel".equalsIgnoreCase(mode)
            || (StringUtils.isBlank(mode) && StringUtils.isNotBlank(redisClientConfig.getNodeAddrList()))) {
            initSentinelServer(config, redisClientConfig);
        } else {
            initSingleServer(config, redisClientConfig);
        }

        redissonClient = Redisson.create(config);
    }

    private void initSingleServer(Config config, RedisClientConfig redisClientConfig) {
        log.info("Init SingleServer redissonClient, host: {}, port: {}", redisClientConfig.getRedisHost(),
            redisClientConfig.getRedisPort());

        SingleServerConfig singleConfig = config.useSingleServer();
        singleConfig.setAddress(
            REDIS_PREFIX + redisClientConfig.getRedisHost() + SYMBOL_CONCAT + redisClientConfig.getRedisPort());
        if (StringUtils.isNotBlank(redisClientConfig.getRedisPassword())) {
            singleConfig.setPassword(redisClientConfig.getRedisPassword());
        }
        singleConfig.setConnectionMinimumIdleSize(redisClientConfig.getConnectionMinimumIdleSize());
        singleConfig.setConnectionPoolSize(redisClientConfig.getConnectionPoolSize());
    }

    private void initSentinelServer(Config config, RedisClientConfig redisClientConfig) {
        log.info("Init SentinelServers client, addr list: {}", redisClientConfig.getNodeAddrList());

        // 设置网络映射：redis节点 -> itep
        SentinelServersConfig sentinelServersConfig = config.useSentinelServers();
        HostPortNatMapper hostPortNatMapper = new HostPortNatMapper();
        Map<String, String> natMapperMap = new HashMap<>();
        String[] redisNodeAddrArray = redisClientConfig.getNodeAddrList().split(SYMBOL_SPLIT);
        String[] redisNodePorts = redisClientConfig.getTargetPorts().split(SYMBOL_SPLIT);
        for (int i = 0; i < redisNodeAddrArray.length && i < redisNodePorts.length; i++) {
            natMapperMap.put(redisNodeAddrArray[i],
                redisClientConfig.getRedisHost() + SYMBOL_CONCAT + redisNodePorts[i]);
            String[] sentiPorts = redisClientConfig.getSentinelPorts().split(SYMBOL_SPLIT);
            for (String port : sentiPorts) {
                String[] parts = redisNodeAddrArray[i].split(SYMBOL_CONCAT);
                if (parts.length > 0) {
                    natMapperMap.put(parts[0] + SYMBOL_CONCAT + port,
                        redisClientConfig.getRedisHost() + SYMBOL_CONCAT + port);
                }
            }
        }
        hostPortNatMapper.setHostsPortMap(natMapperMap);
        sentinelServersConfig.setNatMapper(hostPortNatMapper);

        // 设置哨兵节点
        List<String> redisSentinelAddrList = new ArrayList<>();
        String[] sentiPorts = redisClientConfig.getSentinelPorts().split(SYMBOL_SPLIT);
        for (String port : sentiPorts) {
            redisSentinelAddrList.add(redisClientConfig.getRedisHost() + SYMBOL_CONCAT + port);
        }
        sentinelServersConfig.setCheckSentinelsList(false).setMasterName(redisClientConfig.getMasterName())
            // apikey 功能依赖从主节点读取
            .setReadMode(ReadMode.MASTER).setSentinelAddresses(redisSentinelAddrList.stream().map(url -> {
                if (url.startsWith(REDIS_PREFIX) || url.startsWith(REDISSON_PREFIX)) {
                    return url;
                }
                return REDIS_PREFIX + url;
            }).collect(Collectors.toList()));
        if (StringUtils.isNotBlank(redisClientConfig.getRedisPassword())) {
            sentinelServersConfig.setPassword(redisClientConfig.getRedisPassword());
        }

        sentinelServersConfig.setMasterConnectionPoolSize(redisClientConfig.getConnectionPoolSize());
        sentinelServersConfig.setMasterConnectionMinimumIdleSize(redisClientConfig.getConnectionMinimumIdleSize());
    }

    private void initClusterServer(Config config, RedisClientConfig redisClientConfig) {
        log.info("Init ClusterServer redissonClient, node list: {}", redisClientConfig.getClusterNodeList());
        ClusterServersConfig clusterServersConfig = config.useClusterServers();

        List<String> nodesList = new ArrayList<>();
        String[] nodes = redisClientConfig.getClusterNodeList().split(SYMBOL_SPLIT);
        for (String addr : nodes) {
            nodesList.add(REDIS_PREFIX + addr);
        }
        clusterServersConfig.setNodeAddresses(nodesList);

        if (StringUtils.isNotBlank(redisClientConfig.getRedisPassword())) {
            clusterServersConfig.setPassword(redisClientConfig.getRedisPassword());
        }

        clusterServersConfig.setMasterConnectionPoolSize(redisClientConfig.getConnectionPoolSize());
        clusterServersConfig.setMasterConnectionMinimumIdleSize(redisClientConfig.getConnectionMinimumIdleSize());

        // apikey 功能依赖从主节点读取
        clusterServersConfig.setReadMode(ReadMode.MASTER);
        clusterServersConfig.setSubscriptionMode(SubscriptionMode.MASTER);
    }

    @Override
    public boolean exists(String key) {
        return redissonClient.getBucket(key).isExists();
    }

    @Override
    public String get(String key) {
        try {
            // 主路径：默认 JsonJacksonCodec，保留 Jackson 流式解码保护（双编码数据 + 溢出清理链路原样）
            RBucket<String> bucket = redissonClient.getBucket(key);
            return bucket.get();
        } catch (Exception e) {
            // 仅格式解码失败（如 runtime 单编码数据缺 @class）时 fallback StringCodec 读原文；
            // 溢出（StreamConstraintsException）/连接故障等不 fallback，向上抛出维持原语义
            if (isFormatDecodeError(e)) {
                RBucket<String> fallbackBucket = redissonClient.getBucket(key, StringCodec.INSTANCE);
                return fallbackBucket.get();
            }
            throw e;
        }
    }

    /**
     * 判断是否为格式解码失败（区别于数据溢出与连接故障）。
     * 异常链含 StreamConstraintsException 视为溢出（不 fallback，触发清理）；其余 Jackson 解码异常视为格式失败。
     */
    private boolean isFormatDecodeError(Throwable e) {
        boolean formatError = false;
        Throwable cause = e;
        while (cause != null) {
            if (cause instanceof StreamConstraintsException) {
                return false;
            }
            if (cause instanceof JsonProcessingException) {
                formatError = true;
            }
            cause = cause.getCause();
        }
        return formatError;
    }

    /**
     * 原文读取（SPI 契约）：StringCodec 绕过 JSON 编解码直接取存储原文。
     */
    @Override
    public String getRaw(String key) {
        RBucket<String> bucket = redissonClient.getBucket(key, StringCodec.INSTANCE);
        return bucket.get();
    }

    /**
     * Redisson 实现类专属的按 Codec 读取（历史接缝，不在 SPI 接口面上）。
     * SPI 层的原文读取请使用 {@link #getRaw(String)}。
     *
     * @param key 键
     * @param codec 编解码器
     * @return 解码后的值
     */
    public String get(String key, Codec codec) {
        RBucket<String> bucket = redissonClient.getBucket(key, codec);
        return bucket.get();
    }

    @Override
    public void set(String key, String value, Duration duration) {
        redissonClient.getBucket(key).set(value, duration);
    }

    /**
     * 原文写入（SPI 契约）：StringCodec 绕过 JSON 编解码直接按字符串存储，
     * 否则默认 JsonJacksonCodec 会把 String 写成 JSON 字符串字面量（多一层引号）。
     */
    @Override
    public void setRaw(String key, String value, Duration duration) {
        RBucket<String> bucket = redissonClient.getBucket(key, StringCodec.INSTANCE);
        bucket.set(value, duration);
    }

    @Override
    public void set(String key, String value) {
        redissonClient.getBucket(key).set(value);
    }

    @Override
    public void setObj(String key, Object value) {
        RBucket<Object> bucket = redissonClient.getBucket(key, StringCodec.INSTANCE);
        bucket.set(value);
    }

    @Override
    public boolean expire(String key, Duration duration) {
        return redissonClient.getBucket(key).expire(duration);
    }

    @Override
    public boolean delete(String key) {
        return redissonClient.getBucket(key).delete();
    }

    @Override
    public void scoredSortedSet(String key, Long timeStamp, String str) {
        // 根据set中的元素判断，如果是新元素则添加，如果是相同元素则更新
        RScoredSortedSet<String> sortedSet = redissonClient.getScoredSortedSet(key);
        sortedSet.add(timeStamp, str);
    }

    @Override
    public List<String> scoredSortedGet(String key, Long startTime, Long endTime) {
        // 查询set中指定时间范围内的元素
        RScoredSortedSet<String> sortedSet = redissonClient.getScoredSortedSet(key);
        Collection<String> inRangeList = sortedSet.valueRange(startTime, true, endTime, true);
        return inRangeList.stream().toList();
    }

    @Override
    public void scoredSortedRemoveList(String key, Long startTime, Long endTime) {
        // 删除set中指定时间范围内的元素
        RScoredSortedSet<String> sortedSet = redissonClient.getScoredSortedSet(key);
        sortedSet.removeRangeByScore(startTime, true, endTime, true);
    }

    @Override
    public void scoredSortedRemove(String key, String str) {
        // 删除set中指定元素
        RScoredSortedSet<String> sortedSet = redissonClient.getScoredSortedSet(key);
        sortedSet.remove(str);
    }

    @Override
    public Map<String, Object> getAll(List<String> keyList) {
        return redissonClient.getBuckets().get(keyList.toArray(new String[0]));
    }

    @Override
    public RedisLock getLock(String key) {
        RLock lock = redissonClient.getLock(key);
        return new RedisLockRedisson(lock);
    }

    private record RedisLockRedisson(RLock lock) implements RedisLock {
        @Override
        public boolean tryLock(Duration maxWait) throws Exception {
            if (lock == null) {
                return false;
            }
            return lock.tryLock(maxWait.toNanos(), TimeUnit.NANOSECONDS);
        }

        @Override
        public void unlock() {
            if (lock != null && lock.isHeldByCurrentThread()) {
                lock.unlock();
            }
        }
    }

    @Override
    public long getAndIncrement(String key, long timeoutSeconds) {
        RAtomicLong atomicLong = redissonClient.getAtomicLong(
            CommonOptions.name(key).timeout(Duration.ofSeconds(timeoutSeconds)));

        return atomicLong.getAndIncrement();
    }

    @Override
    public long addAndGet(String key, long dela, long timeoutSeconds) {
        RAtomicLong atomicLong = redissonClient.getAtomicLong(
            CommonOptions.name(key).timeout(Duration.ofSeconds(timeoutSeconds)));
        if (dela == 0) {
            return atomicLong.get();
        }

        return atomicLong.addAndGet(dela);
    }

    @Override
    public void deleteByPrefix(String prefix) {
        redissonClient.getKeys().deleteByPattern(prefix + "*");
    }

    @Override
    public void rPushAll(String key, List<String> values, Duration duration) {
        RList<String> list = redissonClient.getList(key, StringCodec.INSTANCE);
        if (values != null && !values.isEmpty()) {
            list.addAll(values);
        }
        // 刷新 TTL，活跃事件流保活
        list.expire(duration);
    }

    @Override
    public List<String> lRange(String key, int start, int end) {
        RList<String> list = redissonClient.getList(key, StringCodec.INSTANCE);
        List<String> range = list.range(start, end);
        return range == null ? new ArrayList<>() : range;
    }

    @Override
    public void lTrim(String key, int start, int end) {
        RList<String> list = redissonClient.getList(key, StringCodec.INSTANCE);
        list.trim(start, end);
    }

    @Override
    public long lLen(String key) {
        RList<String> list = redissonClient.getList(key, StringCodec.INSTANCE);
        return list.size();
    }

    @Override
    public void setAndKeepTtl(String key, String value, Duration initialDuration) {
        RBucket<String> bucket = redissonClient.getBucket(key);
        long remainTtl = bucket.remainTimeToLive();
        if (remainTtl < 0 || remainTtl > initialDuration.toMillis()) {
            bucket.set(value, initialDuration);
        } else {
            bucket.set(value, Duration.ofMillis(remainTtl));
        }
    }

    /**
     * 关闭底层 Redisson 客户端并释放连接池（实现类专属生命周期方法，不在 SPI 接口面上）。
     * 供测试与停机钩子使用；应用容器内由容器生命周期托管，通常无需调用。
     */
    public void shutdown() {
        if (redissonClient != null && !redissonClient.isShutdown()) {
            redissonClient.shutdown();
        }
    }
}
