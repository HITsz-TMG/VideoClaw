#### 压缩项目

```
cd /home/wmd/projects
tar --exclude='VideoClaw/data' -czf VideoClaw.tar.gz VideoClaw
```

```
cd /home/wmd/projects
tar --exclude='VideoClaw/data' \
    --exclude='VideoClaw/.git' \
    --exclude='VideoClaw/tmp_verify' \
    --exclude='*/node_modules' \
    --exclude='*/__pycache__' \
    -czf VideoClaw.tar.gz VideoClaw
```

zip 版本：

```
cd /home/wmd/projects
zip -r VideoClaw.zip VideoClaw -x 'VideoClaw/data/*' -x 'VideoClaw/data'
```

```
cd /home/wmd/projects
zip -r VideoClaw.zip VideoClaw \
    -x 'VideoClaw/data/*' -x 'VideoClaw/data' \
    -x 'VideoClaw/.git/*' -x 'VideoClaw/.git' \
    -x 'VideoClaw/tmp_verify/*' -x 'VideoClaw/tmp_verify' \
    -x '*/node_modules/*' -x '*/node_modules' \
    -x '*/__pycache__/*' -x '*/__pycache__'
```
