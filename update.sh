#!/usr/bin/env bash

git config --global http.postBuffer 3048576000

git config --global user.name "josscity"

git config --global user.email "jossmail@126.com"

git add *.*

git commit -m "update 4 sub machine"

git push -u origin master

git pull

